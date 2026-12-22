"""Admission and live-target denial without creating any services or records."""
from pathlib import Path
from types import SimpleNamespace
import runpy
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bca_qa_host import admit, DATABASE, NODE


class Cluster:
    def __init__(self, memory='4Gi', used='1Gi', reserved='512Mi', healthy=True):
        self.memory, self.used, self.reserved, self.healthy = memory, used, reserved, healthy
    def request(self, path):
        if path.startswith('/api/v1/nodes/'):
            return {'status': {'conditions': [{'type': key, 'status': value} for key, value in
                [('Ready', 'True' if self.healthy else 'False'), ('DiskPressure', 'False'), ('MemoryPressure', 'False'), ('PIDPressure', 'False')]],
                'allocatable': {'memory': self.memory, 'cpu': '4'}}}
        return {'usage': {'memory': self.used}}
    def list(self, path):
        return [{'metadata': {'namespace': 'unrelated'}, 'spec': {'nodeName': NODE,
            'containers': [{'resources': {'requests': {'memory': self.reserved, 'cpu': '500m'}}}]}, 'status': {'phase': 'Running'}}]


class HostedQaSafety(unittest.TestCase):
    def test_admission_retains_actual_and_reserved_memory_plus_safety(self):
        self.assertEqual(admit(Cluster())['reserve_mi'], 512)
        for cluster in [Cluster(used='3Gi'), Cluster(reserved='3Gi'), Cluster(healthy=False)]:
            with self.subTest(cluster=cluster), self.assertRaises(ValueError):
                admit(cluster)
    def test_seed_rejects_live_databases_before_any_orm_access(self):
        for database in ['accounting_full_gdb_20261218', 'accounting_trial', 'postgres']:
            with self.subTest(database=database), self.assertRaises(AssertionError):
                runpy.run_path(str(Path(__file__).resolve().parents[1] / 'bca_qa_seed.py'),
                    init_globals={'env': SimpleNamespace(cr=SimpleNamespace(dbname=database))})
        self.assertTrue(DATABASE.startswith('accounting_bca_qa_'))
