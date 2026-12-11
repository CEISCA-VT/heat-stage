"""Python laptop GUI. Hardware is enabled only after Connect and an explicit command."""
import math
from pathlib import Path
import queue
import re
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

from experiment import Experiment, Stage


class Window:
    def __init__(self, root, preview=False):
        self.root, self.exp, self.preview = root, None, preview
        self.events = queue.Queue()
        self.values = {}
        self.times, self.temps, self.targets = [], [], []
        self.time_origin = None
        self.freqs, self.mags, self.reals, self.imags = [], [], [], []
        root.title("Temperature stage | UNO Q + Analog Discovery 3")
        root.geometry("1200x850")
        root.minsize(980, 720)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background="#f4f6f7")
        style.configure("TButton", padding=(10, 7))
        style.configure("Stop.TButton", foreground="#ffffff", background="#b62d36")
        style.configure("TLabelFrame.Label", font=("Segoe UI", 10, "bold"))
        top = ttk.Frame(root, padding=12)
        top.pack(fill="x")
        ttk.Label(top, text="Temperature stage", font=("Segoe UI", 18, "bold")).pack(side="left")
        self.link = ttk.Label(top, text="Disconnected")
        self.link.pack(side="right")
        bar = ttk.Frame(root, padding=(12, 0, 12, 10))
        bar.pack(fill="x")
        ttk.Label(bar, text="UNO Q bridge").pack(side="left")
        self.url = tk.StringVar(value="http://127.0.0.1:7000")
        ttk.Entry(bar, textvariable=self.url, width=29).pack(side="left", padx=8)
        self.connect_button = ttk.Button(bar, text="Connect", command=self.connect)
        self.connect_button.pack(side="left")
        self.output = Path(__file__).resolve().parent.parent / "measurements"
        ttk.Button(bar, text="Output folder", command=self.choose_output).pack(side="right")
        self.readout = ttk.Label(root, text="Temperature: -- C     Target: -- C     Heater: 0%     Fan: --%     State: --",
                                 padding=12, font=("Segoe UI", 12))
        self.readout.pack(fill="x")
        body = ttk.Frame(root, padding=12)
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body, width=325)
        left.pack(side="left", fill="y", padx=(0, 14))
        notebook = ttk.Notebook(left)
        notebook.pack(fill="both", expand=True)
        cycle = ttk.Frame(notebook, padding=10)
        notebook.add(cycle, text="Temperature")
        for key, label, default in [
            ("sensor", "Sensor name", "PZT_001"),
            ("high", "Hold / high (C)", "50"), ("low", "Low (C)", "25"),
            ("high_dwell", "High dwell (s)", "60"), ("low_dwell", "Low dwell (s)", "60"),
            ("cycles", "Cycles", "10"), ("ramp", "Heating ramp (C/min)", "2"),
            ("tolerance", "Tolerance (+/- C)", "1"),
        ]:
            self.field(cycle, key, label, default)
        sweep = ttk.Frame(notebook, padding=10)
        notebook.add(sweep, text="AD3")
        for key, label, default in [
            ("start", "Start (Hz)", "10000"), ("stop", "Stop (Hz)", "1000000"),
            ("points", "Points", "2001"), ("reference", "Reference (ohm)", "1000"),
            ("amplitude", "Excitation (V peak)", "0.5"), ("periods", "Periods per reading", "32"),
            ("averages", "Averages per point", "3"),
        ]:
            self.field(sweep, key, label, default)
        self.field(sweep, "spacing", "Frequency spacing", "Linear", choices=("Linear", "Log"))
        tune = ttk.Frame(notebook, padding=10)
        notebook.add(tune, text="Control")
        for key, label, default in [("kp", "PI Kp (%/C)", "4"), ("ki", "PI Ki (%/C/s)", "0.08"),
                                     ("power", "Heater limit (%)", "40")]:
            self.field(tune, key, label, default)
        self.fan = tk.DoubleVar(value=100)
        ttk.Label(tune, text="Fan PWM duty (%)").grid(row=3, column=0, sticky="w")
        ttk.Scale(tune, from_=30, to=100, variable=self.fan).grid(row=3, column=1, sticky="ew")
        ttk.Button(tune, text="Apply fan", command=lambda: self.command(f"FAN {self.fan.get():.0f}")).grid(
            row=4, column=0, columnspan=2, sticky="ew", pady=(6, 0))

        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True)
        commands = ttk.Frame(right)
        commands.pack(fill="x")
        self.start_buttons = []
        for column, (label, action) in enumerate([("Hold temperature", self.hold),
                              ("Hold + sweep", lambda: self.run(False)),
                              ("Cycle + sweeps", lambda: self.run(True))]):
            button = ttk.Button(commands, text=label, command=action)
            button.grid(row=0, column=column, sticky="ew", padx=(0, 5))
            commands.columnconfigure(column, weight=1)
            self.start_buttons.append(button)
        ttk.Button(commands, text="STOP", style="Stop.TButton", command=self.stop).grid(
            row=1, column=2, sticky="ew", padx=(0, 5), pady=(5, 0))
        ttk.Button(commands, text="Reset fault", command=lambda: self.command("RESET")).grid(
            row=1, column=1, sticky="ew", padx=(0, 5), pady=(5, 0))
        self.figure = Figure(figsize=(7, 6), dpi=100, layout="constrained")
        self.temp_ax, self.z_ax = self.figure.subplots(2, 1)
        self.temperature_line, = self.temp_ax.plot([], [], color="#167a72", label="Measured")
        self.target_line, = self.temp_ax.plot([], [], color="#c67d1f", linestyle="--", label="Commanded")
        self.temp_ax.set(xlabel="Elapsed (min)", ylabel="Temperature (C)")
        self.temp_ax.legend(loc="upper left", fontsize=8)
        self.mag_line, = self.z_ax.plot([], [], color="#167a72", label="|Z|")
        self.real_line, = self.z_ax.plot([], [], color="#c67d1f", label="Re(Z)")
        self.imag_line, = self.z_ax.plot([], [], color="#785f91", label="Im(Z)")
        self.z_ax.set(xlabel="Frequency (Hz)", ylabel="Impedance (ohm)")
        self.z_ax.legend(loc="upper right", fontsize=8)
        for ax in (self.temp_ax, self.z_ax):
            ax.grid(alpha=0.2)
        self.canvas = FigureCanvasTkAgg(self.figure, master=right)
        self.canvas.get_tk_widget().pack(fill="both", expand=True, pady=(8, 0))
        self.progress = ttk.Progressbar(right, mode="determinate")
        self.progress.pack(fill="x", pady=6)
        self.log = tk.Text(right, height=5, font=("Consolas", 9), wrap="word", state="disabled")
        self.log.pack(fill="x")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(200, self.pump)
        if preview:
            self.connect_button.configure(state="disabled")
            for button in self.start_buttons:
                button.configure(state="disabled")

    def field(self, frame, key, label, default, choices=None):
        row = len(frame.grid_slaves(column=0))
        var = tk.StringVar(value=default)
        self.values[key] = var
        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=2, padx=(0, 8))
        widget = ttk.Combobox(frame, textvariable=var, values=choices, state="readonly", width=10) if choices else \
            ttk.Entry(frame, textvariable=var, width=12)
        widget.grid(row=row, column=1, sticky="ew", pady=2)
        frame.columnconfigure(1, weight=1)

    def publish(self, kind, data):
        self.events.put((kind, data))

    def background(self, action):
        def worker():
            try:
                action()
            except Exception as error:
                self.publish("error", str(error))
        threading.Thread(target=worker, daemon=True).start()

    def connect(self):
        if self.exp is not None:
            return
        if self.preview:
            return
        self.exp = Experiment(Stage(self.url.get()), self.output, self.publish)
        self.connect_button.configure(state="disabled")
        self.write("Logging: " + str(self.exp.session))

    def choose_output(self):
        if self.exp:
            messagebox.showinfo("Output", f"Current session: {self.exp.session}\nRestart the GUI to change its output folder.")
            return
        path = filedialog.askdirectory()
        if path:
            self.output = Path(path)

    def settings(self):
        s = {k: v.get() for k, v in self.values.items()}
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,50}", s["sensor"]):
            raise ValueError("Use letters, digits, _ or - in the sensor name")
        ints = {"points", "periods", "averages", "cycles", "low_dwell", "high_dwell"}
        for key in s.keys() - {"sensor", "spacing"}:
            s[key] = int(s[key]) if key in ints else float(s[key])
            if not math.isfinite(s[key]):
                raise ValueError("All settings must be finite numbers")
        s["fan"] = int(self.fan.get())
        if not 10 <= s["start"] < s["stop"] <= 1e6 or not 2 <= s["points"] <= 10001:
            raise ValueError("Use 10 Hz <= start < stop <= 1 MHz; 2-10001 points")
        if not 1 <= s["averages"] <= 20:
            raise ValueError("Use 1-20 averages per point")
        if not 5 <= s["low"] < s["high"] <= 60:
            raise ValueError("Use 5 C <= low < high <= 60 C")
        return s

    def command(self, text):
        if not self.exp:
            self.write("Connect to the UNO Q first.")
            return
        self.background(lambda: (self.exp.stage.command(text), self.publish("message", text + ": OK")))

    def hold(self):
        try:
            s = self.settings()
            if not self.exp:
                raise ValueError("Connect first")
            self.exp.cancel.clear()
            def action():
                self.exp.command(f"TUNE {s['kp']} {s['ki']} {s['power']} {s['ramp']} {s['tolerance']}")
                self.exp.command(f"FAN {s['fan']}")
                self.exp.command(f"HOLD {s['high']}")
                self.publish("message", f"Holding {s['high']:g} C")
            self.background(action)
        except Exception as error:
            self.write(str(error))

    def run(self, cycle):
        try:
            if not self.exp:
                raise ValueError("Connect first")
            settings = self.settings()
            self.exp.start(settings, cycle)
            for button in self.start_buttons:
                button.configure(state="disabled")
        except Exception as error:
            self.write(str(error))

    def stop(self):
        if self.exp:
            self.exp.cancel.set()
            self.background(self.exp.stop)

    def write(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", str(text) + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def pump(self):
        redraw = False
        while True:
            try:
                kind, data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "status":
                self.link.configure(text=f"Connected | MAX{data['ic']} | cycle {data['cycles']} | {data['fault']}")
                number = lambda value: "--" if value is None else f"{value:.2f}"
                self.readout.configure(text=f"Temperature: {number(data['temp'])} C    Target: {number(data['target'])} C"
                                       f"    Heater: {data['heat']:.1f}%    Fan: {data['fan']}%    {data['state']}")
                if data["temp"] is not None:
                    if self.time_origin is None:
                        self.time_origin = data["ms"]
                    self.times.append(((data["ms"] - self.time_origin) % (2**32)) / 60000)
                    self.temps.append(data["temp"])
                    self.targets.append(float("nan") if data["target"] is None else data["target"])
                    self.times, self.temps, self.targets = self.times[-3000:], self.temps[-3000:], self.targets[-3000:]
                    redraw = True
            elif kind == "point":
                if data["index"] == 1:
                    self.freqs, self.mags, self.reals, self.imags = [], [], [], []
                self.freqs.append(data["frequency_hz"])
                self.mags.append(data["z_magnitude_ohm"])
                self.reals.append(data["z_real_ohm"])
                self.imags.append(data["z_imag_ohm"])
                self.z_ax.set_title(data["name"], fontsize=10)
                self.progress.configure(maximum=data["total"], value=data["index"])
                redraw = True
            elif kind == "connection":
                self.link.configure(text="UNO Q disconnected")
                self.readout.configure(text="No fresh temperature telemetry")
            elif kind == "finished":
                for button in self.start_buttons:
                    button.configure(state="normal")
            else:
                self.write(("ERROR: " if kind == "error" else "") + str(data))
        if redraw:
            self.temperature_line.set_data(self.times, self.temps)
            self.target_line.set_data(self.times, self.targets)
            self.mag_line.set_data(self.freqs, self.mags)
            self.real_line.set_data(self.freqs, self.reals)
            self.imag_line.set_data(self.freqs, self.imags)
            for ax in (self.temp_ax, self.z_ax):
                ax.relim(); ax.autoscale_view()
            self.canvas.draw_idle()
        self.root.after(250, self.pump)

    def close(self):
        if self.exp:
            self.exp.close()
        self.root.destroy()


if __name__ == "__main__":
    import sys
    root = tk.Tk()
    window = Window(root, preview="--preview" in sys.argv)
    root.mainloop()
