import ctypes
import json
import os
import platform
import shutil
import subprocess
import threading
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
from pathlib import Path


JST = timezone(timedelta(hours=9))
MIB = 1024**2


def now():
    return datetime.now(JST).isoformat(timespec="milliseconds")


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


class MemoryStatus(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
        (field, ctypes.c_uint64) for field in (
            "physical_total", "physical_available", "commit_limit", "commit_available",
            "virtual_total", "virtual_available", "extended",
        )
    ]


class ProcessMemory(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.DWORD), ("page_faults", wintypes.DWORD),
        ("peak_working_set", ctypes.c_size_t), ("working_set", ctypes.c_size_t),
    ] + [(f"quota_or_pagefile_{index}", ctypes.c_size_t) for index in range(6)]


class WindowsMemory:
    def __init__(self):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MemoryStatus)]
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.get_process_memory = ctypes.WinDLL("psapi").GetProcessMemoryInfo
        self.get_process_memory.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessMemory), wintypes.DWORD]

    def system(self):
        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not self.kernel.GlobalMemoryStatusEx(ctypes.byref(status)):
            return {}
        return {
            "ram_total_mib": round(status.physical_total / MIB, 1),
            "ram_available_mib": round(status.physical_available / MIB, 1),
            "commit_used_mib": round((status.commit_limit - status.commit_available) / MIB, 1),
        }

    def rss(self, pid):
        handle = self.kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            status = ProcessMemory()
            status.length = ctypes.sizeof(status)
            if self.get_process_memory(handle, ctypes.byref(status), status.length):
                return round(status.working_set / MIB, 1)
            return None
        finally:
            self.kernel.CloseHandle(handle)


class FormattedCounter(ctypes.Structure):
    _fields_ = [("status", wintypes.DWORD), ("value", ctypes.c_double)]


class CounterItem(ctypes.Structure):
    _fields_ = [("name", wintypes.LPWSTR), ("counter", FormattedCounter)]


class WindowsCounters:
    # PDH accepts English names even when the Windows counter names are localized.
    def __init__(self):
        self.pdh = ctypes.WinDLL("pdh")
        self.pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wintypes.HANDLE)]
        self.pdh.PdhAddEnglishCounterW.argtypes = [
            wintypes.HANDLE, wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wintypes.HANDLE),
        ]
        self.pdh.PdhCollectQueryData.argtypes = [wintypes.HANDLE]
        self.pdh.PdhCloseQuery.argtypes = [wintypes.HANDLE]
        self.pdh.PdhGetFormattedCounterValue.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(FormattedCounter),
        ]
        self.pdh.PdhGetFormattedCounterArrayW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        self.query = wintypes.HANDLE()
        self.counters = {}
        if self.pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.query)) != 0:
            return
        for key, path in (
            ("pages_input_per_s", r"\Memory\Pages Input/sec"),
            ("pages_output_per_s", r"\Memory\Pages Output/sec"),
            ("pagefile_usage_pct", r"\Paging File(_Total)\% Usage"),
            ("shared", r"\GPU Process Memory(*)\Shared Usage"),
            ("dedicated", r"\GPU Process Memory(*)\Dedicated Usage"),
        ):
            handle = wintypes.HANDLE()
            if self.pdh.PdhAddEnglishCounterW(self.query, path, 0, ctypes.byref(handle)) == 0:
                self.counters[key] = handle

    def close(self):
        if self.query:
            self.pdh.PdhCloseQuery(self.query)

    def process_gpu_bytes(self, key, pid):
        handle = self.counters.get(key)
        if not handle:
            return None
        size, count = wintypes.DWORD(), wintypes.DWORD()
        read = self.pdh.PdhGetFormattedCounterArrayW
        read(handle, 0x200, ctypes.byref(size), ctypes.byref(count), None)
        if not size.value:
            return None
        data = ctypes.create_string_buffer(size.value)
        if read(handle, 0x200, ctypes.byref(size), ctypes.byref(count), data) != 0:
            return None
        items = (CounterItem * count.value).from_buffer(data)
        matches = [item.counter.value for item in items
                   if item.name.startswith(f"pid_{pid}_") and item.counter.status in (0, 1)]
        return round(sum(matches) / MIB, 1) if matches else None

    def sample(self, pid):
        if not self.query or self.pdh.PdhCollectQueryData(self.query) != 0:
            return {}
        sample = {}
        for key in ("pages_input_per_s", "pages_output_per_s", "pagefile_usage_pct"):
            value = FormattedCounter()
            if key in self.counters and self.pdh.PdhGetFormattedCounterValue(
                self.counters[key], 0x200, None, ctypes.byref(value)
            ) == 0 and value.status in (0, 1):
                sample[key] = round(value.value, 2)
        if pid:
            for key in ("shared", "dedicated"):
                sample[f"server_gpu_{key}_mib"] = self.process_gpu_bytes(key, pid)
        return sample


def gpu_sample():
    command = [
        "nvidia-smi", "--id=0",
        "--query-gpu=name,driver_version,memory.total,memory.used,memory.free,compute_cap",
        "--format=csv,noheader,nounits",
    ]
    try:
        output = subprocess.check_output(command, timeout=3, text=True, stderr=subprocess.DEVNULL,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        name, driver, total, used, free, compute = (part.strip() for part in output.strip().split(","))
        return {"gpu": name, "driver": driver, "compute_capability": compute,
                "vram_total_mib": int(total), "vram_used_mib": int(used), "vram_free_mib": int(free)}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def hardware_report(config):
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        cpu, _ = winreg.QueryValueEx(key, "ProcessorNameString")
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
        current = {name: winreg.QueryValueEx(key, name)[0] for name in ("EditionID", "DisplayVersion", "CurrentBuildNumber", "UBR")}
    models_folder = Path(os.path.expandvars(config["model"]["path"])).parent
    inventory = Path(os.path.expandvars(config.get("model_inventory", "%USERPROFILE%/.lmstudio/models")))
    model_disk = shutil.disk_usage(models_folder)
    workspace_disk = shutil.disk_usage(Path.cwd())
    return {
        "measured_at": now(), "cpu": cpu.strip(), "logical_processors": os.cpu_count(),
        "os": platform.platform(), "windows_registry": current, "python": platform.python_version(),
        **WindowsMemory().system(), **gpu_sample(),
        "workspace": str(Path.cwd()), "model_storage": str(models_folder),
        "original_model_inventory": str(inventory),
        "workspace_disk_free_gib": round(workspace_disk.free / 1024**3, 2),
        "model_disk_free_gib": round(model_disk.free / 1024**3, 2),
        "existing_gguf": [{"name": file.name, "bytes": file.stat().st_size}
                          for file in sorted(inventory.rglob("*.gguf"))],
    }


class Monitor:
    def __init__(self, output, server=None, interval=0.4):
        self.output = output
        self.server = server
        self.related_client = None
        self.interval = interval
        self.phase = "baseline"
        self.stop = threading.Event()
        self.memory = WindowsMemory()
        self.samples = []
        self.thread = threading.Thread(target=self.run, name="resource-monitor", daemon=True)

    def run(self):
        counters = WindowsCounters()
        try:
            with (self.output / "resources.jsonl").open("x", encoding="utf-8") as file:
                while not self.stop.is_set():
                    phase = self.phase
                    process = self.server.process if self.server else None
                    pid = process.pid if process and process.poll() is None else None
                    child = self.related_client
                    launcher_pid = child.pid if child and child.poll() is None else None
                    child_pid = None
                    if launcher_pid:
                        try:
                            worker = json.loads((self.output / "reopen-process.json").read_text(encoding="utf-8"))
                            child_pid = worker["python_pid"]
                        except (OSError, ValueError, KeyError):
                            # The venv launcher may run briefly before the worker starts.
                            pass
                    sample = {
                        "at": now(), "phase": phase, "server_pid": pid, "related_python_pid": child_pid,
                        **gpu_sample(), **self.memory.system(), **counters.sample(pid),
                        "python_rss_mib": self.memory.rss(os.getpid()),
                        "server_rss_mib": self.memory.rss(pid) if pid else None,
                        "related_python_rss_mib": self.memory.rss(child_pid) if child_pid else None,
                        "related_launcher_rss_mib": self.memory.rss(launcher_pid)
                        if launcher_pid and launcher_pid != child_pid else None,
                    }
                    if sample["python_rss_mib"] is not None:
                        sample["rss_sum_mib"] = round(sample["python_rss_mib"] + (sample["server_rss_mib"] or 0)
                                                      + (sample["related_python_rss_mib"] or 0)
                                                      + (sample["related_launcher_rss_mib"] or 0), 1)
                    self.samples.append(sample)
                    file.write(json.dumps(sample, ensure_ascii=False) + "\n")
                    file.flush()
                    self.stop.wait(self.interval)
        finally:
            counters.close()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *details):
        self.stop.set()
        self.thread.join()
        summary = {}
        for phase in dict.fromkeys(["all", *(sample["phase"] for sample in self.samples)]):
            samples = [sample for sample in self.samples if phase in ("all", sample["phase"])]
            row = {"sample_count": len(samples)}
            for field, aggregate in (
                ("vram_used_mib", max), ("vram_free_mib", min), ("ram_available_mib", min),
                ("python_rss_mib", max), ("server_rss_mib", max), ("related_python_rss_mib", max),
                ("related_launcher_rss_mib", max), ("rss_sum_mib", max),
                ("server_gpu_shared_mib", max), ("server_gpu_dedicated_mib", max),
                ("pages_input_per_s", max), ("pages_output_per_s", max), ("pagefile_usage_pct", max),
            ):
                values = [s[field] for s in samples if s.get(field) is not None]
                row[field] = aggregate(values) if values else None
            summary[phase] = row
        write_json(self.output / "resource-summary.json", summary)
