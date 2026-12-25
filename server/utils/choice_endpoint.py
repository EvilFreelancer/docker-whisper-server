import json
import random
import re
import shutil
import subprocess

import pynvml as nvml
from pynvml import NVMLError

from utils import get_logger

_log = get_logger()

INTEL_SAMPLE_TIMEOUT = 0.25


def get_nvidia_gpu_utilization():
    """Use NVML indices, which may differ from the host PCI device order."""
    loads = []
    try:
        nvml.nvmlInit()
        try:
            for index in range(nvml.nvmlDeviceGetCount()):
                try:
                    handle = nvml.nvmlDeviceGetHandleByIndex(index)
                    load = nvml.nvmlDeviceGetUtilizationRates(handle).gpu
                except NVMLError as exc:
                    _log.warning("Cannot read NVIDIA GPU %s: %s", index, exc)
                    continue
                loads.append({'gpu': f'NVIDIA-{index}', 'load': load})
        finally:
            nvml.nvmlShutdown()
    except NVMLError as exc:
        _log.debug("NVML unavailable: %s", exc)
    return loads


def get_amd_gpu_utilization():
    """Получает загрузку AMD GPU через rocm-smi."""
    try:
        result = subprocess.run(
            ['rocm-smi', '--showuse'], capture_output=True, text=True, check=True, timeout=1,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        _log.warning("Cannot read AMD utilization: %s", exc)
        return []

    loads = []
    for line in result.stdout.splitlines():
        match = re.search(r'GPU\[(\d+)\]\s*:\s*GPU use \(%\):\s*(\d+)', line)
        if not match:
            match = re.search(r'GPU\s+(\d+).*?(\d+)%', line)
        if match:
            loads.append({'gpu': f'AMD-{match[1]}', 'load': int(match[2])})
    return loads


def get_intel_gpu_utilization():
    """Read one complete sample from the continuous intel_gpu_top JSON stream."""
    try:
        output = subprocess.run(
            ['intel_gpu_top', '-J', '-s', '100'], capture_output=True, check=True, timeout=INTEL_SAMPLE_TIMEOUT,
        ).stdout
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout
    except (OSError, subprocess.SubprocessError) as exc:
        _log.warning("Cannot read Intel utilization: %s", exc)
        return []

    if not output:
        return []
    try:
        sample, _ = json.JSONDecoder().raw_decode(output.decode().lstrip(' \r\n\t['))
        engines = sample['engines']
        if isinstance(engines, dict):
            engines = engines.values()
        busy = [float(engine['busy']) for engine in engines if 'busy' in engine]
    except (ValueError, KeyError, TypeError) as exc:
        _log.warning("Invalid Intel utilization sample: %s", exc)
        return []
    return [{'gpu': 'Intel-0', 'load': sum(busy) / len(busy)}] if busy else []


def get_all_gpu_utilization(indices):
    """Skip lower-priority probes once the configured indices are covered."""
    loads = get_nvidia_gpu_utilization()
    missing = indices.difference(reading['gpu'].split('-', 1)[1] for reading in loads)
    if missing and shutil.which('rocm-smi'):
        amd = get_amd_gpu_utilization()
        loads.extend(amd)
        missing.difference_update(reading['gpu'].split('-', 1)[1] for reading in amd)
    if '0' in missing and shutil.which('intel_gpu_top'):
        loads.extend(get_intel_gpu_utilization())
    return loads


def get_least_loaded_server(local_servers, gpu_loads):
    """Выбирает сервер с минимальной загрузкой GPU."""
    # Config uses bare indices. Keep NVIDIA, AMD, Intel priority for overlapping indices.
    loads = {}
    for reading in gpu_loads:
        index = reading['gpu'].split('-', 1)[1]
        loads.setdefault(index, reading['load'])

    available = [ep for ep in local_servers if str(ep['gpu']) in loads]
    if not available:
        return random.choice(local_servers)
    return min(available, key=lambda ep: loads[str(ep['gpu'])])


def select_best_server(endpoints):
    """Выбираем оптимальный сервер на основе загрузки GPU и вероятности."""
    if not endpoints:
        _log.error("Нет доступных серверов.")
        return None

    local_servers = [ep for ep in endpoints if 'gpu' in ep]
    cloud_servers = [ep for ep in endpoints if 'gpu' not in ep]
    if not local_servers:
        return random.choice(cloud_servers)
    if cloud_servers:
        weights = [len(local_servers), len(cloud_servers)]
        if random.choices(['local', 'cloud'], weights=weights, k=1)[0] == 'cloud':
            return random.choice(cloud_servers)

    if len(local_servers) == 1:
        return local_servers[0]
    indices = {str(ep['gpu']) for ep in local_servers}
    return get_least_loaded_server(local_servers, get_all_gpu_utilization(indices))
