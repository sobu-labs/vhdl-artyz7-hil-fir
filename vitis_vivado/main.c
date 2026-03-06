#include <stdio.h>
#include <string.h>
#include <stdarg.h>
#include "platform.h"
#include "xil_types.h"
#include "xuartps.h"
#include "xgpio.h"
#include "xparameters.h"

#define FILTER_TAPS   19
#define BLOCK_SAMPLES 1024   /* must match BUFFER_DEPTH generic in fir_emulation_interface.vhdl */

/* ctrl_in bit positions (PS -> PL) */
#define CTRL_WR_EN  0x1u   /* write one sample into input buffer  */
#define CTRL_RD_EN  0x2u   /* advance output buffer read pointer  */
#define CTRL_ACK    0x4u   /* done reading; reset state machine   */

/* status_out bit positions (PL -> PS) */
#define STATUS_DONE 0x1u   /* output buffer fully populated       */
#define STATUS_BUSY 0x2u   /* FIR processing in progress          */

XUartPs Uart_Ps;

static int  initUartFcn(UINTPTR BaseAddress);
static void waitCycles(unsigned count);
static u16  readSample(void);
static void sendOutput(u16 sample);
static void sendStringUart(const char *msg);
static void sendHex32(u32 val);
static void loadCoefficients(XGpio *gpioCoeff, XGpio *gpioCoeffWe);

int main(void)
{
    init_platform();

    XGpio GpioDataIn, GpioDataOut, GpioCtrl, GpioStatus, GpioResetN;
    XGpio GpioCoeff, GpioCoeffWe;

    if (XGpio_Initialize(&GpioDataIn,  XPAR_GPIO_DATA_IN_BASEADDR))  { xil_printf("GpioDataIn fail\n\r");  return -1; }
    if (XGpio_Initialize(&GpioDataOut, XPAR_GPIO_DATA_OUT_BASEADDR)) { xil_printf("GpioDataOut fail\n\r"); return -1; }
    if (XGpio_Initialize(&GpioCtrl,    XPAR_GPIO_CTRL_BASEADDR))     { xil_printf("GpioCtrl fail\n\r");    return -1; }
    if (XGpio_Initialize(&GpioStatus,  XPAR_GPIO_STATUS_BASEADDR))   { xil_printf("GpioStatus fail\n\r");  return -1; }
    if (XGpio_Initialize(&GpioResetN,  XPAR_GPIO_RESETN_BASEADDR))   { xil_printf("GpioResetN fail\n\r");  return -1; }
    if (XGpio_Initialize(&GpioCoeff,   XPAR_GPIO_COEFF_BASEADDR))    { xil_printf("GpioCoeff fail\n\r");   return -1; }
    if (XGpio_Initialize(&GpioCoeffWe, XPAR_GPIO_COEFF_WE_BASEADDR)) { xil_printf("GpioCoeffWe fail\n\r"); return -1; }

    /* PS -> PL outputs */
    XGpio_SetDataDirection(&GpioDataIn,  1, 0x00000000);
    XGpio_SetDataDirection(&GpioCtrl,    1, 0x00000000);
    XGpio_SetDataDirection(&GpioResetN,  1, 0x00000000);
    XGpio_SetDataDirection(&GpioCoeff,   1, 0x00000000);
    XGpio_SetDataDirection(&GpioCoeffWe, 1, 0x00000000);
    /* PL -> PS inputs */
    XGpio_SetDataDirection(&GpioDataOut, 1, 0xFFFFFFFF);
    XGpio_SetDataDirection(&GpioStatus,  1, 0xFFFFFFFF);

    /* Initial state */
    XGpio_DiscreteWrite(&GpioResetN,  1, 0);
    XGpio_DiscreteWrite(&GpioCtrl,    1, 0);
    XGpio_DiscreteWrite(&GpioDataIn,  1, 0);
    XGpio_DiscreteWrite(&GpioCoeff,   1, 0);
    XGpio_DiscreteWrite(&GpioCoeffWe, 1, 0);

    if (initUartFcn(XPAR_UART0_BASEADDR) != 0) {
        xil_printf("UART init failed!\n\r");
        return -1;
    }

    waitCycles(100);
    XGpio_DiscreteWrite(&GpioResetN, 1, 1);

    while (1) {
        sendStringUart("READY\r\n");

        /* Wait for 'C' (load coefficients) or 'S' (skip) from host */
        u8 cmd = 0;
        u32 ticks = 0;
        while (XUartPs_Recv(&Uart_Ps, &cmd, 1) < 1) {
            waitCycles(1000);
            if (++ticks >= 500000) break;   /* ~2 s timeout: re-send READY */
        }
        if (ticks >= 500000) continue;

        if (cmd == 'C') {
            loadCoefficients(&GpioCoeff, &GpioCoeffWe);
        }

        /* Phase 1: receive BLOCK_SAMPLES from host, fill PL input buffer */
        for (u32 i = 0; i < BLOCK_SAMPLES; i++) {
            u16 sample = readSample();

            XGpio_DiscreteWrite(&GpioDataIn, 1, (u32)sample);
            waitCycles(5);
            XGpio_DiscreteWrite(&GpioCtrl, 1, CTRL_WR_EN);
            waitCycles(5);
            XGpio_DiscreteWrite(&GpioCtrl, 1, 0);
            waitCycles(5);
        }

        /* Phase 2: wait for PL to finish processing
         * PL runs the FIR at clock rate; takes BLOCK_SAMPLES + PIPELINE_DEPTH
         * PL clocks (~16 us at 62.5 MHz).  Poll with a generous timeout.     */
        u32 timeout = 0;
        while ((XGpio_DiscreteRead(&GpioStatus, 1) & STATUS_DONE) == 0) {
            waitCycles(100);
            if (++timeout > 200000) {
                sendStringUart("ERR: PL done timeout\r\n");
                break;
            }
        }

        /* Phase 3: drain output buffer and stream results to host */
        for (u32 i = 0; i < BLOCK_SAMPLES; i++) {
            u32 dout = XGpio_DiscreteRead(&GpioDataOut, 1);
            sendOutput((u16)(dout & 0xFFFF));

            if (i < BLOCK_SAMPLES - 1) {
                /* Advance PL read pointer to next output sample */
                XGpio_DiscreteWrite(&GpioCtrl, 1, CTRL_RD_EN);
                waitCycles(5);
                XGpio_DiscreteWrite(&GpioCtrl, 1, 0);
                waitCycles(5);
            }
        }

        /* Phase 4: acknowledge - resets PL state machine to IDLE */
        XGpio_DiscreteWrite(&GpioCtrl, 1, CTRL_ACK);
        waitCycles(5);
        XGpio_DiscreteWrite(&GpioCtrl, 1, 0);
    }

    cleanup_platform();
    return 0;
}

static void loadCoefficients(XGpio *gpioCoeff, XGpio *gpioCoeffWe)
{
    for (u32 tap = 0; tap < FILTER_TAPS; tap++) {
        u8 cbuf[2]; int cnt = 0;
        while (cnt < 2) { cnt += XUartPs_Recv(&Uart_Ps, &cbuf[cnt], 2 - cnt); }
        u16 coeff_val = (u16)(((u16)cbuf[0] << 8) | (u16)cbuf[1]);

        u32 packed = ((tap & 0x1F) << 16) | (u32)coeff_val;
        XGpio_DiscreteWrite(gpioCoeff,   1, packed);
        waitCycles(5);
        XGpio_DiscreteWrite(gpioCoeffWe, 1, 1);
        waitCycles(5);
        XGpio_DiscreteWrite(gpioCoeffWe, 1, 0);
        waitCycles(5);
    }
}

static int initUartFcn(UINTPTR BaseAddress)
{
    XUartPs_Config *Config = XUartPs_LookupConfig(BaseAddress);
    if (!Config) return -1;
    if (XUartPs_CfgInitialize(&Uart_Ps, Config, Config->BaseAddress) != 0) return -1;
    XUartPs_SetBaudRate(&Uart_Ps, 921600);
    return 0;
}

static void waitCycles(unsigned count)
{
    volatile unsigned i;
    for (i = 0; i < count; i++) {}
}

static u16 readSample(void)
{
    u8 buf[2]; int cnt = 0;
    while (cnt < 2) { cnt += XUartPs_Recv(&Uart_Ps, &buf[cnt], 2 - cnt); }
    return (u16)(((u16)buf[0] << 8) | (u16)buf[1]);
}

static void sendOutput(u16 sample)
{
    u8 buf[2];
    buf[0] = (u8)(sample >> 8);
    buf[1] = (u8)(sample & 0xFF);
    int sent = 0;
    while (sent < 2) {
        sent += XUartPs_Send(&Uart_Ps, &buf[sent], 2 - sent);
        while (XUartPs_IsSending(&Uart_Ps)) {}
    }
}

static void sendStringUart(const char *msg)
{
    int length = (int)strlen(msg), sent = 0;
    while (sent < length) {
        sent += XUartPs_Send(&Uart_Ps, (u8*)&msg[sent], length - sent);
        while (XUartPs_IsSending(&Uart_Ps)) {}
    }
}

static void sendHex32(u32 val)
{
    static const char hex[] = "0123456789ABCDEF";
    char buf[11];
    buf[0] = '0'; buf[1] = 'x';
    for (int i = 0; i < 8; i++)
        buf[2 + i] = hex[(val >> (28 - 4 * i)) & 0xF];
    buf[10] = '\0';
    sendStringUart(buf);
}
