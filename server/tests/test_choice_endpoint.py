import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

from pynvml import NVMLError_NotSupported

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]), *sys.path]):
    from utils import choice_endpoint as routing


class SelectBestServerTest(unittest.TestCase):
    def setUp(self):
        self.first = {'base_url': 'http://whisper:9000/inference', 'gpu': 0}
        self.second = {'base_url': 'http://whisper2:9000/inference', 'gpu': 1}
        self.cloud = {'base_url': 'https://remote/inference'}

    @patch.object(routing, 'get_all_gpu_utilization')
    def test_single_local_endpoint_needs_no_probe(self, probe):
        self.assertIs(routing.select_best_server([self.first]), self.first)
        probe.assert_not_called()

    @patch.object(routing, 'get_all_gpu_utilization')
    def test_selects_less_busy_gpu(self, probe):
        probe.return_value = [{'gpu': 'NVIDIA-0', 'load': 90}, {'gpu': 'NVIDIA-1', 'load': 5}]
        with patch.object(routing.random, 'choice', return_value=self.first):
            self.assertIs(routing.select_best_server([self.first, self.second]), self.second)
        probe.assert_called_once_with({'0', '1'})

    def test_falls_back_to_local_choice_without_matching_metrics(self):
        servers = [self.first, self.second]
        for loads in ([], [{'gpu': 'NVIDIA-2', 'load': 10}]):
            with (
                self.subTest(loads=loads),
                patch.object(routing, 'get_all_gpu_utilization', return_value=loads),
                patch.object(routing.random, 'choice', return_value=self.second) as pick,
            ):
                self.assertIs(routing.select_best_server(servers), self.second)
                pick.assert_called_once_with(servers)

    @patch.object(routing, 'get_all_gpu_utilization')
    def test_mixed_pool_only_probes_when_local_wins(self, probe):
        servers = [self.first, self.second, self.cloud]
        probe.return_value = [{'gpu': 'NVIDIA-1', 'load': 0}]
        with patch.object(routing.random, 'choices', side_effect=[['cloud'], ['local']]) as pick:
            self.assertIs(routing.select_best_server(servers), self.cloud)
            pick.assert_called_with(['local', 'cloud'], weights=[2, 1], k=1)
            probe.assert_not_called()
            self.assertIs(routing.select_best_server(servers), self.second)
            probe.assert_called_once_with({'0', '1'})

    @patch.object(routing, 'get_all_gpu_utilization')
    def test_cloud_only_and_empty_pools_need_no_probe(self, probe):
        self.assertIs(routing.select_best_server([self.cloud]), self.cloud)
        self.assertIsNone(routing.select_best_server([]))
        probe.assert_not_called()


class GpuProbeTest(unittest.TestCase):
    def test_complete_nvml_data_skips_external_tools(self):
        endpoints = [{'gpu': 0}, {'gpu': '1'}]
        loads = [{'gpu': 'NVIDIA-0', 'load': 30}, {'gpu': 'NVIDIA-1', 'load': 10}]
        with (
            patch.object(routing, 'get_nvidia_gpu_utilization', return_value=loads),
            patch.object(routing.shutil, 'which', return_value='/usr/bin/tool'),
            patch.object(subprocess, 'run', side_effect=FileNotFoundError) as run,
        ):
            self.assertIs(routing.select_best_server(endpoints), endpoints[1])
            run.assert_not_called()

    @patch.object(routing, 'nvml')
    def test_nvml_uses_visible_indices_and_releases_after_read_error(self, nvml):
        nvml.nvmlDeviceGetCount.return_value = 2
        nvml.nvmlDeviceGetUtilizationRates.side_effect = [SimpleNamespace(gpu=8), NVMLError_NotSupported()]
        with patch.object(routing.shutil, 'which', return_value=None):
            loads = routing.get_all_gpu_utilization({'0', '1'})
        self.assertEqual(loads, [{'gpu': 'NVIDIA-0', 'load': 8}])
        self.assertEqual(nvml.nvmlDeviceGetHandleByIndex.call_args_list, [call(0), call(1)])
        nvml.nvmlInit.assert_called_once_with()
        nvml.nvmlShutdown.assert_called_once_with()

    def test_external_probes_have_a_deadline(self):
        for probe in (routing.get_amd_gpu_utilization, routing.get_intel_gpu_utilization):
            with (
                self.subTest(probe=probe),
                patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('gpu', 1)) as run,
            ):
                self.assertEqual(probe(), [])
                self.assertGreater(run.call_args.kwargs['timeout'], 0)

    def test_intel_stream_uses_complete_sample_before_timeout(self):
        output = b'[\n{"engines":{"Render/3D":{"busy":25.0},"Video":{"busy":5.0}}},\n{'
        timeout = subprocess.TimeoutExpired('intel_gpu_top', 0.25, output=output)
        with patch.object(subprocess, 'run', side_effect=timeout):
            self.assertEqual(routing.get_intel_gpu_utilization(), [{'gpu': 'Intel-0', 'load': 15}])

    def test_amd_reads_all_devices_in_one_call(self):
        result = subprocess.CompletedProcess([], 0, 'GPU[0] : GPU use (%): 45\nGPU[1] : GPU use (%): 0\n')
        with patch.object(subprocess, 'run', return_value=result) as run:
            self.assertEqual(routing.get_amd_gpu_utilization(), [
                {'gpu': 'AMD-0', 'load': 45}, {'gpu': 'AMD-1', 'load': 0},
            ])
            run.assert_called_once()
