import importlib.util
import logging
import pathlib
import sys
import types
import unittest


def load_choice_endpoint():
    pynvml = types.ModuleType("pynvml")
    for name in (
        "nvmlInit",
        "nvmlDeviceGetHandleByIndex",
        "nvmlDeviceGetUtilizationRates",
        "nvmlDeviceGetCount",
        "nvmlShutdown",
    ):
        setattr(pynvml, name, lambda *args, **kwargs: None)
    sys.modules["pynvml"] = pynvml

    utils = types.ModuleType("utils")
    utils.get_logger = lambda: logging.getLogger("test")
    sys.modules["utils"] = utils

    path = pathlib.Path(__file__).resolve().parents[1] / "utils" / "choice_endpoint.py"
    spec = importlib.util.spec_from_file_location("choice_endpoint", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SelectBestServerTest(unittest.TestCase):
    def test_local_only_endpoint_uses_gpu_utilization(self):
        choice_endpoint = load_choice_endpoint()
        endpoint = {"base_url": "http://whisper:9000/inference", "gpu": 0}
        loads = [{"gpu": "NVIDIA-0", "load": 5}]
        choice_endpoint.get_all_gpu_utilization = lambda: loads

        selected = choice_endpoint.select_best_server([endpoint])

        self.assertEqual(selected, endpoint)


if __name__ == "__main__":
    unittest.main()
