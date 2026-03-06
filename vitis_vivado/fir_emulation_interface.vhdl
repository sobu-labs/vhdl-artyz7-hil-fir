library IEEE;
use IEEE.STD_LOGIC_1164.ALL;
use IEEE.NUMERIC_STD.ALL;

-- fir_emulation_interface (buffered block mode)
--
-- The PS fills an input buffer of BUFFER_DEPTH samples via wr_en strobes.
-- The PL then feeds every sample to the FIR at clock rate (fully deterministic).
-- When the output buffer is filled, done is asserted.
-- The PS drains the output buffer via rd_en strobes, then pulses ack to reset.
--
-- ctrl_in  [0]=wr_en  [1]=rd_en  [2]=ack   (edge-detected, PS->PL)
-- status_out [0]=done  [1]=busy             (level,         PL->PS)
--
-- Coefficient update (unchanged from single-sample version):
--   coeff_gpio [20:16]=tap_index [15:0]=int16_value, pulse coeff_we

entity fir_emulation_interface is
    Generic (
        BUFFER_DEPTH   : integer := 1024;
        PIPELINE_DEPTH : integer := 3
    );
    Port (
        clk        : in  STD_LOGIC;
        resetn     : in  STD_LOGIC;
        data_in    : in  STD_LOGIC_VECTOR(15 downto 0);
        ctrl_in    : in  STD_LOGIC_VECTOR(2 downto 0);
        data_out   : out STD_LOGIC_VECTOR(15 downto 0);
        status_out : out STD_LOGIC_VECTOR(1 downto 0);
        coeff_gpio : in  STD_LOGIC_VECTOR(31 downto 0);
        coeff_we   : in  STD_LOGIC
    );
end fir_emulation_interface;

architecture Behavioral of fir_emulation_interface is

    component fir
        Generic (
            FILTER_TAPS  : integer := 19;
            INPUT_WIDTH  : integer := 16;
            COEFF_WIDTH  : integer := 16;
            OUTPUT_WIDTH : integer := 16
        );
        Port (
            clk        : in  STD_LOGIC;
            valid      : in  STD_LOGIC;
            coeff_we   : in  STD_LOGIC;
            coeff_addr : in  STD_LOGIC_VECTOR(4 downto 0);
            coeff_data : in  STD_LOGIC_VECTOR(15 downto 0);
            data_i     : in  STD_LOGIC_VECTOR(15 downto 0);
            data_o     : out STD_LOGIC_VECTOR(15 downto 0)
        );
    end component;

    type sample_buf_t is array(0 to BUFFER_DEPTH-1) of signed(15 downto 0);
    signal input_buf  : sample_buf_t := (others => (others => '0'));
    signal output_buf : sample_buf_t := (others => (others => '0'));

    type state_t is (IDLE, FILLING, RUNNING, READY);
    signal state : state_t := IDLE;

    signal wr_ptr  : integer range 0 to BUFFER_DEPTH-1 := 0;
    signal rd_ptr  : integer range 0 to BUFFER_DEPTH-1 := 0;

    -- run_cnt goes up to BUFFER_DEPTH + PIPELINE_DEPTH - 2 (last output clock)
    signal run_cnt : integer range 0 to BUFFER_DEPTH + PIPELINE_DEPTH - 1 := 0;

    signal ctrl_prev   : STD_LOGIC_VECTOR(2 downto 0) := (others => '0');
    signal wr_en_pulse : STD_LOGIC;
    signal rd_en_pulse : STD_LOGIC;
    signal ack_pulse   : STD_LOGIC;

    signal fir_valid   : STD_LOGIC := '0';
    signal fir_data_i  : STD_LOGIC_VECTOR(15 downto 0) := (others => '0');
    signal fir_data_o  : STD_LOGIC_VECTOR(15 downto 0);

    -- Registered output buffer read: 1-cycle latency, fine given PS AXI latency
    signal rd_data     : signed(15 downto 0) := (others => '0');

    signal done_flag   : STD_LOGIC := '0';
    signal busy_flag   : STD_LOGIC := '0';

begin

    fir_inst : fir
        Generic map (
            FILTER_TAPS  => 19,
            INPUT_WIDTH  => 16,
            COEFF_WIDTH  => 16,
            OUTPUT_WIDTH => 16
        )
        Port map (
            clk        => clk,
            valid      => fir_valid,
            coeff_we   => coeff_we,
            coeff_addr => coeff_gpio(20 downto 16),
            coeff_data => coeff_gpio(15 downto 0),
            data_i     => fir_data_i,
            data_o     => fir_data_o
        );

    -- Rising-edge detection: ctrl_in bits may stay high for many PL clocks (PS is slow)
    wr_en_pulse <= ctrl_in(0) and not ctrl_prev(0);
    rd_en_pulse <= ctrl_in(1) and not ctrl_prev(1);
    ack_pulse   <= ctrl_in(2) and not ctrl_prev(2);

    -- Continuously read output buffer into registered rd_data.
    -- rd_ptr changes at most once per PS AXI transaction, so the 1-cycle lag is invisible.
    process(clk)
    begin
        if rising_edge(clk) then
            rd_data <= output_buf(rd_ptr);
        end if;
    end process;

    -- Main state machine
    process(clk)
    begin
        if rising_edge(clk) then
            ctrl_prev <= ctrl_in;

            if resetn = '0' then
                state      <= IDLE;
                wr_ptr     <= 0;
                rd_ptr     <= 0;
                run_cnt    <= 0;
                fir_valid  <= '0';
                fir_data_i <= (others => '0');
                done_flag  <= '0';
                busy_flag  <= '0';
            else
                case state is

                    -- IDLE: waiting for first sample write
                    when IDLE =>
                        done_flag <= '0';
                        busy_flag <= '0';
                        fir_valid <= '0';
                        if wr_en_pulse = '1' then
                            input_buf(0) <= signed(data_in);
                            wr_ptr <= 1;
                            state  <= FILLING;
                        end if;

                    -- FILLING: PS loads all BUFFER_DEPTH samples
                    when FILLING =>
                        if wr_en_pulse = '1' then
                            input_buf(wr_ptr) <= signed(data_in);
                            if wr_ptr = BUFFER_DEPTH - 1 then
                                -- Last sample received; start FIR processing
                                run_cnt   <= 0;
                                busy_flag <= '1';
                                state     <= RUNNING;
                            else
                                wr_ptr <= wr_ptr + 1;
                            end if;
                        end if;

                    -- RUNNING: PL clocks FIR at full rate
                    -- Feed samples on clocks 0..BUFFER_DEPTH-1 (valid=1).
                    -- Pipeline output for sample k emerges at clock k+(PIPELINE_DEPTH-1).
                    -- Last output at run_cnt = BUFFER_DEPTH + PIPELINE_DEPTH - 2.
                    when RUNNING =>
                        -- Drive FIR input
                        if run_cnt < BUFFER_DEPTH then
                            fir_valid  <= '1';
                            fir_data_i <= std_logic_vector(input_buf(run_cnt));
                        else
                            fir_valid  <= '0';
                            fir_data_i <= (others => '0');
                        end if;

                        -- Capture FIR output into output buffer (offset by pipeline depth)
                        if run_cnt >= PIPELINE_DEPTH - 1 then
                            output_buf(run_cnt - (PIPELINE_DEPTH - 1)) <= signed(fir_data_o);
                        end if;

                        -- Transition when the last output has been captured
                        if run_cnt = BUFFER_DEPTH + PIPELINE_DEPTH - 2 then
                            done_flag <= '1';
                            busy_flag <= '0';
                            rd_ptr    <= 0;
                            state     <= READY;
                        else
                            run_cnt <= run_cnt + 1;
                        end if;

                    -- READY: PS drains output buffer
                    -- rd_data tracks output_buf(rd_ptr) with 1-cycle registered latency.
                    -- PS reads data_out, then pulses rd_en to advance to next sample.
                    -- PS pulses ack when all samples have been read.
                    when READY =>
                        if rd_en_pulse = '1' and rd_ptr < BUFFER_DEPTH - 1 then
                            rd_ptr <= rd_ptr + 1;
                        end if;
                        if ack_pulse = '1' then
                            done_flag <= '0';
                            wr_ptr    <= 0;
                            state     <= IDLE;
                        end if;

                end case;
            end if;
        end if;
    end process;

    data_out      <= std_logic_vector(rd_data);
    status_out(0) <= done_flag;
    status_out(1) <= busy_flag;

end Behavioral;
