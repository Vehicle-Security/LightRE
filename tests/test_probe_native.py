"""Run the real packaged JNI probe through ARM64 machine code and the Rehost runner."""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from rehost.contract import configure
from rehost.runner import execute_case
from rehost.workflow import WORKFLOWS
from utils.records import digest, write_json


@unittest.skipUnless(all(shutil.which(tool) for tool in ('java', 'javac', 'mvn')),
                     'Native probe checks require Java, javac and Maven')
class ProbeNativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shutil.which('aarch64-linux-gnu-gcc') or shutil.which('clang')
        if compiler is None:
            raise unittest.SkipTest('An ARM64 cross compiler is required')
        cls.temporary = tempfile.TemporaryDirectory(prefix='lightre-probe-native-')
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        cls.fixture = Path(__file__).parent / 'fixtures/probe'
        cls.harness = cls.root / 'harness'
        cls.harness.mkdir()
        shutil.copyfile(WORKFLOWS / 'pom.xml', cls.harness / 'pom.xml')
        result = subprocess.run(
            ['mvn', '-o', '-B', '-ntp', 'compile', 'dependency:build-classpath',
             '-Dmdep.outputFile=classpath.txt'], cwd=cls.harness,
            text=True, capture_output=True, timeout=60)
        if result.returncode:
            raise unittest.SkipTest('unidbg/Maven dependencies are not cached; no downloads attempted')
        java_home = Path(shutil.which('javac')).resolve().parent.parent
        if not (java_home / 'include/jni.h').is_file():
            raise unittest.SkipTest('The JDK JNI headers are required')
        source = cls.harness / 'src/main/java/lightre'
        (source / 'support').mkdir(parents=True)
        shutil.copyfile(WORKFLOWS / 'src/lightre/support/ProbeJni.java', source / 'support/ProbeJni.java')
        shutil.copyfile(cls.fixture / 'ProbeNativeHarness.java', source / 'ProbeNativeHarness.java')
        cls.directory = cls.root / 'sample'
        (cls.directory / 'binary').mkdir(parents=True)
        cls.binary = cls.directory / 'binary/original.so'
        target_flags = ['--target=aarch64-linux-gnu', '-fuse-ld=lld'] if Path(compiler).name.startswith('clang') else []
        result = subprocess.run(
            [compiler, *target_flags, '-shared', '-fPIC', '-nostdlib', '-fno-stack-protector',
             '-Wl,--build-id=none', '-Wl,-z,max-page-size=4096',
             '-I' + str(java_home / 'include'), '-I' + str(java_home / 'include/linux'),
             str(cls.fixture / 'probe_native.c'), '-o', str(cls.binary)],
            text=True, capture_output=True, timeout=30)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        with sqlite3.connect(cls.directory / 'index.sqlite') as connection:
            connection.execute('CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)')
            connection.execute('INSERT INTO metadata VALUES (?,?)', ('sha256', digest(cls.binary)))
        cases = cls.root / 'cases.json'
        write_json(cases, [{'id': mode, 'request': {'mode': mode},
                            'input_sha256': hashlib.sha256(b'').hexdigest()}
                           for mode in ('strict', 'probe')])
        configure(cls.directory, harness=cls.harness, cases_file=cases,
                  main_class='lightre.ProbeNativeHarness', verification='observe')

    def test_probe_reaches_later_native_jni_calls_but_cannot_pass_verification(self):
        strict = execute_case(self.directory, {'mode': 'strict'}, timeout=90)
        self.assertEqual(strict['status'], 'execution_failed', strict)
        strict_root = Path(strict['run'])
        strict_observation = json.loads((strict_root / 'observation.json').read_text())
        self.assertEqual(strict_observation['native_calls'], 0)
        self.assertEqual(len(strict_observation['missing_environment']), 1)
        self.assertIn('label()Ljava/lang/String;', strict_observation['missing_environment'][0]['signature'])
        self.assertNotIn('probe_answer', strict_observation['missing_environment'][0])

        probe = execute_case(self.directory, {'mode': 'probe'}, timeout=90)
        self.assertEqual(probe['build']['exit_code'], 0, probe)
        self.assertEqual(probe['execution']['exit_code'], 0, probe)
        observation = probe['observation']
        self.assertEqual(observation['status'], 'returned')
        self.assertEqual(observation['native_calls'], 1)
        self.assertEqual(observation['result']['reached'], 31)
        gaps = observation['missing_environment']
        self.assertGreaterEqual(len(gaps), 7)
        self.assertTrue(any('tail()Ljava/lang/String;' in gap['signature'] for gap in gaps))
        self.assertTrue(all(gap.get('probe_answer') is not None and gap.get('reason') for gap in gaps))
        self.assertEqual(probe['status'], 'mismatch')
        self.assertFalse(probe['passed'])
        self.assertFalse(probe['observed'])
        self.assertTrue(any('Exploration run (mode=probe)' in item for item in probe['differences']))
        self.assertTrue((Path(probe['run']) / 'manifest.json').is_file())
        self.assertTrue((Path(probe['run']) / 'harness/src/main/java/lightre/support/ProbeJni.java').is_file())
