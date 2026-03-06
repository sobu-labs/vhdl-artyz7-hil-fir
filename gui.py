#!/usr/bin/env python3
import sys, time, serial
import numpy as np
import scipy.signal as sig
import matplotlib
matplotlib.use("Qt5Agg")
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QSlider, QComboBox, QLineEdit, QFrame
)
from PyQt5.QtCore import Qt, QTimer
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure

# ---------------------------------------------------------------------------
# FIR filter configuration
# ---------------------------------------------------------------------------
FILTER_TAPS   = 19    # must match VHDL generic FILTER_TAPS
BLOCK_SAMPLES = 1024  # must match BUFFER_DEPTH generic in fir_emulation_interface.vhdl

# Default coefficients - the original hardcoded values from fir.vhdl (int16).
# The VHDL output slice y(0)[30:15] divides the MAC result by 2^15, so the
# effective floating-point coefficient for tap i is coeff_int[i] / 2^15.
_DEFAULT_COEFFS_INT = np.array([
    0x07fb, 0x08a5, 0x0942, 0x09ce, 0x0a49, 0x0ab0, 0x0b02,
    0x0b3d, 0x0b61, 0x0b6d, 0x0b61, 0x0b3d, 0x0b02, 0x0ab0,
    0x0a49, 0x09ce, 0x0942, 0x08a5, 0x07fb,
], dtype=np.int16)


def coeffs_from_cutoff(cutoff_hz, fs):
    """Return (int16 array, float array) for a FILTER_TAPS-tap windowed-sinc
    low-pass FIR with the given cutoff, scaled to Q1.15 (±32767)."""
    nyq = fs / 2.0
    cutoff_norm = float(np.clip(cutoff_hz / nyq, 1e-4, 0.9999))
    b_float = sig.firwin(FILTER_TAPS, cutoff_norm)
    b_int16 = np.round(b_float * 32767).astype(np.int16)
    return b_int16, b_int16.astype(float) / 32767.0

# ---------------------------------------------------------------------------
# UART defaults
# ---------------------------------------------------------------------------
PORT_NAME = "/dev/ttyUSB1"
BAUD_RATE = 921600
DEFAULT_FS = 62.5e6  # Hz - matches Zynq FCLK_CLK0


# ---------------------------------------------------------------------------
# Communication
# ---------------------------------------------------------------------------

def _wait_for_ready(ser, total_timeout=10.0):
    """Read lines until one contains 'READY', discarding spurious output."""
    deadline = time.monotonic() + total_timeout
    while time.monotonic() < deadline:
        ser.timeout = min(1.0, deadline - time.monotonic())
        raw = ser.readline()
        line = raw.decode(errors='replace').strip()
        if raw:
            print(f"[serial rx] {raw!r}  →  {line!r}")
        if "READY" in line:
            return
    raise IOError("Timed out waiting for READY prompt from PS")


def run_fir_sequence(port_name, baud_rate, samples_int16, new_coeffs_int16=None):
    """Send BLOCK_SAMPLES samples to the FPGA FIR and return filtered int16 output array.

    samples_int16 must contain exactly BLOCK_SAMPLES elements.
    If new_coeffs_int16 is provided the coefficients are sent before the sample block.
    """
    payload = np.array(samples_int16, dtype=np.int16)
    if len(payload) != BLOCK_SAMPLES:
        raise ValueError(f"Expected {BLOCK_SAMPLES} samples, got {len(payload)}")

    with serial.Serial(port_name, baud_rate, timeout=10) as ser:
        _wait_for_ready(ser)

        if new_coeffs_int16 is not None:
            ser.write(b'C')
            ser.write(np.array(new_coeffs_int16, dtype='>i2').tobytes())
        else:
            ser.write(b'S')

        # Send BLOCK_SAMPLES samples as big-endian int16 (no length prefix needed)
        ser.write(payload.astype('>i2').tobytes())

        # Receive BLOCK_SAMPLES filtered samples
        expected = BLOCK_SAMPLES * 2
        rx = bytearray()
        while len(rx) < expected:
            chunk = ser.read(expected - len(rx))
            if not chunk:
                raise IOError("Timeout waiting for FIR output")
            rx.extend(chunk)

    return np.frombuffer(rx, dtype='>i2').astype(np.int16)


# ---------------------------------------------------------------------------
# Signal generation
# ---------------------------------------------------------------------------

def generate_signal(sig_type, freq_hz, amplitude, n_samples, fs):
    t = np.arange(n_samples) / fs
    if sig_type == "Tone":
        x = amplitude * np.sin(2 * np.pi * freq_hz * t)
    elif sig_type == "Chirp":
        x = amplitude * sig.chirp(t, f0=100, f1=freq_hz, t1=t[-1], method='linear')
    elif sig_type == "Noise":
        rng = np.random.default_rng()
        x = amplitude * rng.standard_normal(n_samples)
    elif sig_type == "Impulse":
        x = np.zeros(n_samples)
        x[0] = amplitude
    else:
        x = np.zeros(n_samples)
    return x


def quantize_int16(x):
    """Clip and quantize to signed 16-bit integer range."""
    clipped = np.clip(x, -32768, 32767)
    return clipped.astype(np.int16)


# ---------------------------------------------------------------------------
# Spectrum helper
# ---------------------------------------------------------------------------

def plot_spectrum(ax, data_float, fs, title, color='b'):
    ax.clear()
    n = len(data_float)
    if n == 0:
        ax.set_title(title)
        return
    freqs = np.fft.rfftfreq(n, 1.0 / fs) / 1e6  # MHz
    mag = np.abs(np.fft.rfft(data_float))
    mag_db = 20 * np.log10(mag / n + 1e-12)
    ax.plot(freqs, mag_db, color=color, linewidth=0.8)
    ax.set_xlabel("Frequency (MHz)", fontsize=8)
    ax.set_ylabel("Magnitude (dB)", fontsize=8)
    ax.set_title(title, fontsize=9)
    ax.tick_params(axis='both', labelsize=7)
    ax.grid(True, linestyle='--', alpha=0.6)


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

class FIRGui(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("FIR Filter HiL")
        self._init_state()
        self._init_ui()

    # ------------------------------------------------------------------ state

    def _init_state(self):
        self.sig_type    = "Tone"
        self.freq_hz     = 1e6        # 1 MHz default tone
        self.amplitude   = 16000.0    # near full-scale int16
        self.fs          = DEFAULT_FS
        self.port_name   = PORT_NAME
        self.baud_rate   = BAUD_RATE
        self.running_loop = False
        self.output_fresh = False
        self.last_input   = None
        self.last_output  = None
        # FIR coefficients — start with the VHDL default (no FPGA update needed)
        self.cutoff_hz       = DEFAULT_FS / 4          # 15.625 MHz default
        self.coeffs_int16    = _DEFAULT_COEFFS_INT.copy()
        self.coeffs_float    = self.coeffs_int16.astype(float) / 32767.0
        self.coeffs_pending  = False  # True when GUI coeffs differ from FPGA

    # ------------------------------------------------------------------ UI

    def _init_ui(self):
        cw = QWidget()
        self.setCentralWidget(cw)
        root = QVBoxLayout()
        root.setSpacing(6)
        root.setContentsMargins(6, 6, 6, 6)
        cw.setLayout(root)

        # ── top: three spectrum plots ──────────────────────────────────────
        plots_row = QHBoxLayout()
        root.addLayout(plots_row)

        self.canvas_in  = self._make_canvas(400, 280)
        self.canvas_out = self._make_canvas(400, 280)
        self.canvas_fr  = self._make_canvas(400, 280)
        plots_row.addWidget(self.canvas_in.fig.canvas)
        plots_row.addWidget(self.canvas_out.fig.canvas)
        plots_row.addWidget(self.canvas_fr.fig.canvas)

        # Draw static FIR frequency response immediately
        self._plot_fir_response()

        # ── controls ──────────────────────────────────────────────────────
        ctrl = QHBoxLayout()
        root.addLayout(ctrl)

        # Signal type
        self.sigtype_combo = QComboBox()
        self.sigtype_combo.addItems(["Tone", "Chirp", "Noise", "Impulse"])
        self.sigtype_combo.currentTextChanged.connect(self._on_sigtype)
        ctrl.addWidget(QLabel("Signal:"))
        ctrl.addWidget(self.sigtype_combo)

        # Frequency slider (0 – fs/2), shown in MHz
        self.freq_label = QLabel(f"Freq: {self.freq_hz/1e6:.2f} MHz")
        self.freq_slider = QSlider(Qt.Horizontal)
        self.freq_slider.setMinimumWidth(120)
        # Slider range: 0.01 MHz – fs/2 MHz in 0.01 MHz steps
        self.freq_slider.setRange(1, int(self.fs / 2 / 1e4))
        self.freq_slider.setValue(int(self.freq_hz / 1e4))
        self.freq_slider.valueChanged.connect(self._on_freq)
        ctrl.addWidget(self.freq_label)
        ctrl.addWidget(self.freq_slider)

        # Amplitude slider (100 – 32767)
        self.amp_label = QLabel(f"Amp: {int(self.amplitude)}")
        self.amp_slider = QSlider(Qt.Horizontal)
        self.amp_slider.setMinimumWidth(100)
        self.amp_slider.setRange(100, 32767)
        self.amp_slider.setValue(int(self.amplitude))
        self.amp_slider.valueChanged.connect(self._on_amp)
        ctrl.addWidget(self.amp_label)
        ctrl.addWidget(self.amp_slider)

        # Sampling frequency
        self.fs_input = QLineEdit(f"{self.fs/1e6:.1f}")
        self.fs_input.setFixedWidth(70)
        self.fs_input.editingFinished.connect(self._on_fs)
        ctrl.addWidget(QLabel("fs (MHz):"))
        ctrl.addWidget(self.fs_input)

        # UART port
        self.port_input = QLineEdit(self.port_name)
        self.port_input.setFixedWidth(120)
        self.port_input.editingFinished.connect(self._on_port)
        ctrl.addWidget(QLabel("Port:"))
        ctrl.addWidget(self.port_input)

        ctrl.addStretch()

        # ── second controls row: cutoff frequency ─────────────────────────
        cutoff_row = QHBoxLayout()
        root.addLayout(cutoff_row)

        cutoff_row.addWidget(QLabel("Cutoff (MHz):"))
        self.cutoff_label = QLabel(f"{self.cutoff_hz/1e6:.3f}")
        self.cutoff_label.setFixedWidth(55)
        cutoff_row.addWidget(self.cutoff_label)

        self.cutoff_slider = QSlider(Qt.Horizontal)
        # Slider in units of 10 kHz steps, range 0.01 MHz – (fs/2 - 0.01 MHz)
        self.cutoff_slider.setRange(1, int((self.fs / 2 - 1e4) / 1e4))
        self.cutoff_slider.setValue(int(self.cutoff_hz / 1e4))
        self.cutoff_slider.valueChanged.connect(self._on_cutoff)
        cutoff_row.addWidget(self.cutoff_slider, stretch=1)

        self.pending_label = QLabel("Coefficients: in sync with FPGA")
        self.pending_label.setStyleSheet("color: green;")
        cutoff_row.addWidget(self.pending_label)

        self.send_coeffs_btn = QPushButton("Send Coefficients Now")
        self.send_coeffs_btn.clicked.connect(self._on_send_coeffs_now)
        cutoff_row.addWidget(self.send_coeffs_btn)

        # ── second controls row: status + buttons ─────────────────────────
        btn_row = QHBoxLayout()
        root.addLayout(btn_row)

        self.status_frame = QFrame()
        self.status_frame.setFixedSize(18, 18)
        self.status_frame.setStyleSheet("background-color: red; border-radius: 9px;")
        self.status_label = QLabel("Stale")
        self.status_label.setStyleSheet("color: red; font-weight: bold;")
        btn_row.addWidget(self.status_frame)
        btn_row.addWidget(self.status_label)

        self.info_label = QLabel("")
        btn_row.addWidget(self.info_label)

        btn_row.addStretch()

        self.run_once_btn = QPushButton("Run Once")
        self.run_once_btn.clicked.connect(self._on_run_once)
        btn_row.addWidget(self.run_once_btn)

        self.run_loop_btn = QPushButton("Run Loop")
        self.run_loop_btn.clicked.connect(self._on_run_loop)
        btn_row.addWidget(self.run_loop_btn)

        self.simulation_timer = QTimer()
        self.simulation_timer.timeout.connect(self._run_single)

        self.resize(1280, 600)
        self._update_plots_empty()

    # ------------------------------------------------------------------ canvas helper

    def _make_canvas(self, w, h):
        fig = Figure(figsize=(w/100, h/100))
        fig.subplots_adjust(left=0.14, right=0.97, bottom=0.18, top=0.88)
        canvas = FigureCanvasQTAgg(fig)
        canvas.setMinimumSize(w, h)
        canvas.fig = fig
        canvas.ax  = fig.add_subplot(111)
        return canvas

    # ------------------------------------------------------------------ slot handlers

    def _on_sigtype(self, text):
        self.sig_type = text
        self._mark_stale()

    def _on_freq(self, value):
        self.freq_hz = value * 1e4
        self.freq_label.setText(f"Freq: {self.freq_hz/1e6:.2f} MHz")
        self._mark_stale()

    def _on_amp(self, value):
        self.amplitude = float(value)
        self.amp_label.setText(f"Amp: {value}")
        self._mark_stale()

    def _on_fs(self):
        try:
            self.fs = float(self.fs_input.text()) * 1e6
            # Update freq and cutoff slider ranges
            self.freq_slider.setRange(1, int(self.fs / 2 / 1e4))
            self.cutoff_slider.setRange(1, int((self.fs / 2 - 1e4) / 1e4))
            self.cutoff_slider.setValue(min(self.cutoff_slider.value(),
                                            self.cutoff_slider.maximum()))
            # Regenerate coefficients for the new fs
            self.coeffs_int16, self.coeffs_float = coeffs_from_cutoff(self.cutoff_hz, self.fs)
            self._set_coeffs_pending(True)
            self._plot_fir_response()
            self._mark_stale()
        except ValueError:
            pass

    def _on_port(self):
        self.port_name = self.port_input.text().strip()

    def _on_cutoff(self, value):
        self.cutoff_hz = value * 1e4
        self.cutoff_label.setText(f"{self.cutoff_hz/1e6:.3f}")
        # Recompute coefficients
        self.coeffs_int16, self.coeffs_float = coeffs_from_cutoff(self.cutoff_hz, self.fs)
        self._set_coeffs_pending(True)
        # Update frequency response plot immediately so user sees the effect
        self._plot_fir_response()
        self._mark_stale()

    def _set_coeffs_pending(self, pending):
        self.coeffs_pending = pending
        if pending:
            self.pending_label.setText("Coefficients: pending FPGA update")
            self.pending_label.setStyleSheet("color: darkorange; font-weight: bold;")
        else:
            self.pending_label.setText("Coefficients: in sync with FPGA")
            self.pending_label.setStyleSheet("color: green;")

    def _on_send_coeffs_now(self):
        """Send the current coefficients to the FPGA using a zero-filled sample block."""
        try:
            run_fir_sequence(self.port_name, self.baud_rate,
                             np.zeros(BLOCK_SAMPLES, dtype=np.int16),
                             new_coeffs_int16=self.coeffs_int16)
            self._set_coeffs_pending(False)
            self.info_label.setText("Coefficients sent to FPGA.")
        except Exception as e:
            self.info_label.setText(f"Coeff send error: {e}")

    # ------------------------------------------------------------------ run

    def _on_run_once(self):
        if self.running_loop:
            self._stop_loop()
        self._run_single()

    def _on_run_loop(self):
        if self.running_loop:
            self._stop_loop()
        else:
            self.running_loop = True
            self.run_loop_btn.setText("Stop Loop")
            self.run_loop_btn.setStyleSheet("background-color: #ff9999;")
            self.run_once_btn.setEnabled(False)
            self._run_single()
            self.simulation_timer.start(200)

    def _stop_loop(self):
        self.simulation_timer.stop()
        self.running_loop = False
        self.run_loop_btn.setText("Run Loop")
        self.run_loop_btn.setStyleSheet("")
        self.run_once_btn.setEnabled(True)

    def _run_single(self):
        x_float = generate_signal(self.sig_type, self.freq_hz, self.amplitude, BLOCK_SAMPLES, self.fs)
        x_int16 = quantize_int16(x_float)

        # Send pending coefficients together with this run (single UART transaction)
        new_coeffs = self.coeffs_int16 if self.coeffs_pending else None

        try:
            y_int16 = run_fir_sequence(self.port_name, self.baud_rate, x_int16,
                                       new_coeffs_int16=new_coeffs)
        except Exception as e:
            self.info_label.setText(f"UART error: {e}")
            self._mark_stale()
            return

        if new_coeffs is not None:
            self._set_coeffs_pending(False)

        self.last_input  = x_int16.astype(float)
        self.last_output = y_int16.astype(float)
        self._update_plots(self.last_input, self.last_output)
        self._mark_fresh()
        self.info_label.setText(
            f"N={BLOCK_SAMPLES}  |  "
            f"in peak={int(np.max(np.abs(x_int16)))}  |  "
            f"out peak={int(np.max(np.abs(y_int16)))}"
        )

    # ------------------------------------------------------------------ plotting

    def _update_plots_empty(self):
        for canvas, title in [
            (self.canvas_in,  "Input Spectrum"),
            (self.canvas_out, "Output Spectrum (FPGA)"),
        ]:
            canvas.ax.clear()
            canvas.ax.set_title(title, fontsize=9)
            canvas.ax.set_xlabel("Frequency (MHz)", fontsize=8)
            canvas.ax.set_ylabel("Magnitude (dB)", fontsize=8)
            canvas.ax.grid(True, linestyle='--', alpha=0.6)
            canvas.draw()

    def _update_plots(self, x_float, y_fpga_float):
        # Python reference output — use the current coefficient set
        y_ref = sig.lfilter(self.coeffs_float, [1.0], x_float)

        # Input spectrum
        plot_spectrum(self.canvas_in.ax, x_float, self.fs, "Input Spectrum", color='steelblue')
        self.canvas_in.draw()

        # Output spectrum: FPGA (blue) + Python reference (orange dashed)
        plot_spectrum(self.canvas_out.ax, y_fpga_float, self.fs, "Output Spectrum", color='steelblue')
        n = len(y_ref)
        freqs_ref = np.fft.rfftfreq(n, 1.0 / self.fs) / 1e6
        mag_ref = np.abs(np.fft.rfft(y_ref))
        mag_ref_db = 20 * np.log10(mag_ref / n + 1e-12)
        self.canvas_out.ax.plot(freqs_ref, mag_ref_db, color='darkorange',
                                linewidth=0.9, linestyle='--', label='Python ref')
        self.canvas_out.ax.legend(fontsize=7)
        self.canvas_out.draw()

    def _plot_fir_response(self):
        ax = self.canvas_fr.ax
        ax.clear()
        w, h = sig.freqz(self.coeffs_float, worN=4096, fs=self.fs)
        h_db = 20 * np.log10(np.abs(h) + 1e-12)
        ax.plot(w / 1e6, h_db, color='forestgreen', linewidth=1.0)
        ax.set_xlabel("Frequency (MHz)", fontsize=8)
        ax.set_ylabel("Magnitude (dB)", fontsize=8)
        ax.set_title("FIR Frequency Response", fontsize=9)
        ax.tick_params(axis='both', labelsize=7)
        ax.grid(True, linestyle='--', alpha=0.6)
        self.canvas_fr.draw()

    # ------------------------------------------------------------------ status

    def _mark_stale(self):
        self.output_fresh = False
        self.status_label.setText("Stale")
        self.status_label.setStyleSheet("color: red; font-weight: bold;")
        self.status_frame.setStyleSheet("background-color: red; border-radius: 9px;")

    def _mark_fresh(self):
        self.output_fresh = True
        self.status_label.setText("Fresh")
        self.status_label.setStyleSheet("color: green; font-weight: bold;")
        self.status_frame.setStyleSheet("background-color: green; border-radius: 9px;")


# ---------------------------------------------------------------------------

def main():
    app = QApplication(sys.argv)
    gui = FIRGui()
    gui.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
