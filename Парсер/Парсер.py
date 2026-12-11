from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from itertools import groupby
import json
import logging
import math
from pathlib import Path
import sys
import threading
import time

from PyQt5 import QtCore, QtWidgets
import pyqtgraph as pg
import serial
import serial.tools.list_ports

BASE = Path(__file__).parent.resolve()
logger = logging.getLogger(__name__)

colors = ["#e6194b",   # красный
        "#3cb44b",   # зелёный
        "#ffe119",   # жёлтый
        "#4363d8",   # синий
        "#f58231",   # оранжевый
        "#911eb4",   # фиолетовый
        "#46f0f0",   # циан
        "#f032e6"]   # маджента
@dataclass
class Graph:
    name: str
    color: str = "w"
    unit: str = ""

    @staticmethod
    def get_graphs(path: Path = BASE / "graphs.json") -> list[Graph]:
        if not path.exists():
            return []
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
            graphs = []
            for i in raw:
                graph = Graph(name = i['name'], color= i['color'], unit = i['unit'])
                graphs.append(graph)
            return(graphs)
    @staticmethod
    def add_graph(
        name: str,
        color: str = "w",
        unit: str = "",
        path: Path = BASE / "graphs.json",
    ) -> None:
        graphs = Graph.get_graphs(path)
        graphs.append(Graph(name=name, color=color, unit=unit))
        data = [{"name": g.name, "color": g.color, "unit": g.unit} for g in graphs]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)


def unit_key(g: Graph) -> str:
    return g.unit or "value"

#----------------------------------------------------------------------------------------------------------------
class Reader:
    def __init__(self, baudrate: int = 115200, maxlen: int = 50_000):
        self._baudrate = baudrate
        self._maxlen = maxlen
        self._port_name: str | None = None
        self._ser: serial.Serial | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._buf: deque[tuple[float, list[float]]] = deque(maxlen=maxlen)
        self._pending: deque[tuple[float, list[float]]] = deque(maxlen=maxlen)
        self._is_debug: bool = False
        self._sample_rate: float = 50.0
        self._t0: float = 0.0
        self.t: float = 0.0

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def is_debug(self) -> bool:
        return self._is_debug

    def find_com(self, cfg_path: Path = BASE / "cfg.json") -> str | None:
        if not cfg_path.exists():
            return None
        with open(cfg_path, "r", encoding="utf-8") as f:
            raw_devices = json.load(f)

        known_pairs: set[tuple[int, int]] = set()
        if isinstance(raw_devices, dict):
            for k, v in raw_devices.items():
                try:
                    a, b = int(k, 16), int(v, 16)
                except (TypeError, ValueError):
                    continue
                # Поддерживаем оба порядка (VID:PID и PID:VID) для совместимости с текущим cfg.json
                known_pairs.add((a, b))
                known_pairs.add((b, a))
        elif isinstance(raw_devices, list):
            for pair in raw_devices:
                if isinstance(pair, (list, tuple)) and len(pair) == 2:
                    try:
                        known_pairs.add((int(pair[0], 16), int(pair[1], 16)))
                    except (TypeError, ValueError):
                        continue

        for p in serial.tools.list_ports.comports():
            if p.vid is not None and p.pid is not None and (p.vid, p.pid) in known_pairs:
                return str(p.device).strip()
        return None

    def add_device(self, vid: str, pid: str, cfg_path: Path = BASE / "cfg.json") -> None:
        vid_norm = f"0x{int(vid.strip(), 16):04X}"
        pid_norm = f"0x{int(pid.strip(), 16):04X}"
        devices: dict[str, str] = {}
        if cfg_path.exists():
            with open(cfg_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    devices = loaded
        # Ключ — PID (уникальнее у одного производителя), значение — VID
        devices[pid_norm] = vid_norm
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(devices, f, ensure_ascii=True, indent=2)

    def _parse_loop(self) -> None:
        while not self._stop.is_set():
            if not self._port_name:
                break
            try:
                with serial.Serial(self._port_name, self._baudrate, timeout=1) as ser:
                    with self._lock:
                        self._ser = ser
                    while not self._stop.is_set():
                        raw = ser.readline().decode("utf-8", errors="ignore").strip()
                        if not raw:
                            continue
                        parts = raw.strip(";").split(";")
                        if len(parts) < 2:
                            logger.warning("Неполная строка от COM-порта: %r", raw)
                            continue
                        try:
                            t = float(parts[0])
                            vals = [float(x) for x in parts[1:]]
                            print(f"t: {t}, vals: {vals}")
                        except ValueError:
                            logger.warning("Ошибка парсинга чисел: %r", raw)
                            continue
                        with self._lock:
                            self._buf.append((t, vals))
                            self._pending.append((t, vals))
                            self.t = t
            except serial.SerialException as exc:
                logger.error("Ошибка COM-порта %s: %s", self._port_name, exc)
                self._stop.wait(timeout=1.0)
            finally:
                with self._lock:
                    self._ser = None

    def _debug_loop(self, sample_rate: float = 50.0) -> None:
        # 3 синусоиды: (амплитуда, частота в Гц)
        waves = (
            (1.0, 0.5),
            (2.5, 1.2),
            (5.0, 0.25),
        )
        dt = 1.0 / sample_rate
        with self._lock:
            self._t0 = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            with self._lock:
                t = now - self._t0
                vals = [amp * math.sin(2.0 * math.pi * freq * t) for amp, freq in waves]
                self._buf.append((t, vals))
                self._pending.append((t, vals))
                self.t = t
            self._stop.wait(timeout=dt)

    def start(self) -> str:
        if self.is_running and not self._is_debug:
            return self._port_name or ""
        port = self.find_com()
        if not port:
            raise RuntimeError("Устройство не найдено среди доступных COM-портов")
        self.stop()
        self._is_debug = False
        self._port_name = port
        self._stop.set()
        logger.info("Подключение к COM-порту %s (%d бод)", port, self._baudrate)
        return port

    def start_debug(self, sample_rate: float = 50.0) -> None:
        if self.is_debug:
            return
        self.stop()
        self._is_debug = True
        self._port_name = "DEBUG"
        self._sample_rate = sample_rate
        self._stop.set()

    def begin_reading(self) -> None:
        if self.is_running:
            return
        if not self._is_debug and (not self._port_name or self._port_name == "DEBUG"):
            raise RuntimeError("Сначала подключите COM-порт или выберите режим отладки")
        self._stop.clear()
        if self._is_debug:
            self._thread = threading.Thread(
                target=self._debug_loop,
                args=(self._sample_rate,),
                daemon=True,
            )
            self._thread.start()
            logger.info("Запущен режим отладки (3 синусоиды, %.1f Гц)", self._sample_rate)
        else:
            self._thread = threading.Thread(target=self._parse_loop, daemon=True)
            self._thread.start()
            logger.info("Начало чтения (%s)", self._port_name)
    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)
            logger.info("Остановка чтения (%s)", self._port_name)
        self._thread = None
        self._is_debug = False

    def pop_new(self) -> list[tuple[float, list[float]]]:
        with self._lock:
            if not self._pending:
                return []
            items = list(self._pending)
            self._pending.clear()
            return items

    def save_data(self, path: Path = BASE / "data.json") -> None:
        with self._lock:
            snapshot = list(self._buf)
        payload = [{"t": t, "values": vals} for t, vals in snapshot]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        logger.info("Сохранено %d записей в %s", len(payload), path)

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()
            self._pending.clear()
            self._t0 = time.monotonic()
            self.t = 0.0
#-----------------------------------------------------------------------------------------------------------------

class GraphWindow(QtWidgets.QMainWindow):
    def __init__(
        self,
        title: str = "Title",
        maxlen: int = 50_000,
        debug: bool = False,
    ):
        super().__init__()
        self.setWindowTitle(title)
        pg.setConfigOptions(antialias=True)

        self._maxlen = maxlen
        self._graphs: list[Graph] = Graph.get_graphs()
        if debug and not self._graphs:
            self._graphs = [
                Graph(name="Синус 1 (A=1.0, 0.5 Гц)", color="#00ffff", unit="sin"),
                Graph(name="Синус 2 (A=2.5, 1.2 Гц)", color="#ffff00", unit="sin"),
                Graph(name="Синус 3 (A=5.0, 0.25 Гц)", color="#00ff00", unit="sin"),
            ]
        self._curves: dict[str, pg.PlotDataItem] = {}
        self._plot_widgets: dict[str, pg.PlotWidget] = {}
        self._col_of: dict[str, int] = {}
        self._x: deque[float] = deque(maxlen=maxlen)
        self._y: dict[str, deque[float]] = {}
        self.reader = Reader(maxlen=maxlen)

        self._main = QtWidgets.QWidget(self)
        self.setCentralWidget(self._main)
        self._main_container = QtWidgets.QHBoxLayout(self._main)

        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)  # нельзя схлопнуть в 0
        self.splitter.setHandleWidth(6)
        self._main_container.addWidget(self.splitter)

        self._plots_widget = QtWidgets.QWidget()
        self._graph_container = QtWidgets.QVBoxLayout(self._plots_widget)
        self._graph_container.setContentsMargins(0, 0, 0, 0)

        self._ctrl_widget = QtWidgets.QWidget()
        self._control_container = QtWidgets.QVBoxLayout(self._ctrl_widget)
        self._control_container.setContentsMargins(8, 8, 8, 8)
        self._build_controls()

        self.splitter.addWidget(self._plots_widget)
        self.splitter.addWidget(self._ctrl_widget)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.resize(1280, 720)
        self._build()
        if debug:
            self._toggle_debug()
        else:
            self._connect_reader()

        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(50)  # 20 Гц
        self.timer.timeout.connect(self._update_plot)
        self.timer.start()

    def _build_controls(self) -> None:
        self._status_label = QtWidgets.QLabel("Не подключено")
        self._status_label.setWordWrap(True)

        btn_connect = QtWidgets.QPushButton("Подключить")
        btn_connect.clicked.connect(self._connect_reader)
        btn_start = QtWidgets.QPushButton("Старт")
        btn_start.clicked.connect(self._start_reader)
        self._btn_debug = QtWidgets.QPushButton("Отладка (синусоиды)")
        self._btn_debug.clicked.connect(self._toggle_debug)

        btn_reset = QtWidgets.QPushButton("Сброс")
        btn_reset.clicked.connect(self._reset)

        btn_save = QtWidgets.QPushButton("Сохранить в data.json")
        btn_save.clicked.connect(self._save_data)

        self._control_container.addWidget(self._status_label)
        self._control_container.addWidget(btn_connect)
        self._control_container.addWidget(self._btn_debug)
        self._control_container.addWidget(btn_reset)
        self._control_container.addWidget(btn_save)
        self._control_container.addWidget(btn_start)
        self._control_container.addStretch()

    def _connect_reader(self) -> None:
        try:
            port = self.reader.start()
            self._btn_debug.setText("Отладка (синусоиды)")
            self._status_label.setText(f"Подключено: {port}")
        except RuntimeError as exc:
            logger.warning("Не удалось подключиться: %s", exc)
            self._status_label.setText(str(exc))
    def _start_reader(self) -> None:
        try:
            self.reader.begin_reading()
            self._status_label.setText(f"Чтение данных с {self.reader._port_name}")
        except RuntimeError as exc:
            logger.warning("Не удалось начать чтение: %s", exc)
            self._status_label.setText(str(exc))
    def _toggle_debug(self) -> None:
        if self.reader.is_debug:
            self.reader.stop()
            self._btn_debug.setText("Отладка (синусоиды)")
            self._status_label.setText("Отладка остановлена")
        else:
            if not self._graphs:
                self._graphs = [
                    Graph(name="Синус 1 (A=1.0, 0.5 Гц)", color="#00ffff", unit="sin"),
                    Graph(name="Синус 2 (A=2.5, 1.2 Гц)", color="#ffff00", unit="sin"),
                    Graph(name="Синус 3 (A=5.0, 0.25 Гц)", color="#00ff00", unit="sin"),
                ]
                self._build()
            self._reset()
            self.reader.start_debug()
            self._btn_debug.setText("Остановить отладку")
            self._status_label.setText("Режим отладки (3 синусоиды)")
    def _build(self) -> None:
        while self._graph_container.count():
            item = self._graph_container.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        self._plot_widgets.clear()
        self._curves.clear()
        self._col_of.clear()
        self._x.clear()
        self._y.clear()

        indexed = list(enumerate(self._graphs))  # [(0, Graph), (1, Graph), ...]
        ordered = sorted(indexed, key=lambda pair: unit_key(pair[1]))
        groups = groupby(ordered, key=lambda pair: unit_key(pair[1]))

        for label, pairs_iter in groups:
            pairs = list(pairs_iter)  # [(col_index, Graph), ...]
            pw = pg.PlotWidget()
            pw.setBackground("k")
            pw.showGrid(x=True, y=True, alpha=0.3)
            pw.addLegend()
            pw.setTitle(label, color="w", size="12pt")
            pw.setLabel("bottom", "t", color="#cccccc")
            pw.setLabel("left", label, color="#cccccc")
            self._graph_container.addWidget(pw)
            self._plot_widgets[label] = pw

            for col_index, g in pairs:
                key = f"{g.name}#{col_index}"  # уникальный ключ
                curve = pw.plot(pen=pg.mkPen(g.color, width=2), name=g.name)
                self._curves[key] = curve
                self._y[key] = deque(maxlen=self._maxlen)
                self._col_of[key] = col_index

        first_pw = next(iter(self._plot_widgets.values()), None)
        if first_pw is not None:
            for pw in self._plot_widgets.values():
                if pw is not first_pw:
                    pw.setXLink(first_pw)

        if not self._plot_widgets:
            lbl = QtWidgets.QLabel("Нет графиков в graphs.json")
            lbl.setAlignment(QtCore.Qt.AlignCenter)
            lbl.setStyleSheet("color: #888;")
            self._graph_container.addWidget(lbl)

        for i in range(self._graph_container.count()):
            self._graph_container.setStretch(i, 1)

    def _update_plot(self) -> None:
        new_samples = self.reader.pop_new()
        if not new_samples:
            return

        for t, values in new_samples:
            self._x.append(t)
            for key, col_index in self._col_of.items():
                v = values[col_index] if col_index < len(values) else float("nan")
                self._y[key].append(v)

        xs = list(self._x)
        for key, curve in self._curves.items():
            curve.setData(xs, list(self._y[key]))

    def _reset(self) -> None:
        self.reader.clear()
        self._x.clear()
        for d in self._y.values():
            d.clear()
        for c in self._curves.values():
            c.setData([], [])

    def _save_data(self) -> None:
        try:
            self.reader.save_data()
            self._status_label.setText("Данные сохранены в data.json")
        except OSError as exc:
            self._status_label.setText(f"Ошибка сохранения: {exc}")

    def closeEvent(self, e) -> None:
        self.timer.stop()
        self.reader.stop()
        super().closeEvent(e)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    debug = "--debug" in sys.argv[1:]
    app = QtWidgets.QApplication(sys.argv)
    w = GraphWindow("COM Plotter", debug=debug)
    w.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
