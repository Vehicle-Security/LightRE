"""Exercise the real JNI probe against cached unidbg APIs, without a target SO."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from rehost.workflow import WORKFLOWS


@unittest.skipUnless(all(shutil.which(tool) for tool in ('java', 'javac', 'mvn')),
                     'JNI probe checks require Java, javac and Maven')
class ProbeJniTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix='lightre-probe-check-')
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)
        shutil.copyfile(WORKFLOWS / 'pom.xml', cls.root / 'pom.xml')
        result = subprocess.run(
            ['mvn', '-o', '-B', '-ntp', 'dependency:build-classpath',
             '-Dmdep.outputFile=classpath.txt'], cwd=cls.root,
            text=True, capture_output=True, timeout=60)
        if result.returncode:
            raise unittest.SkipTest('unidbg/Maven dependencies are not cached; no downloads attempted')
        dependencies = (cls.root / 'classpath.txt').read_text().strip()
        cls.classpath = str(cls.root / 'classes') + os.pathsep + dependencies
        fixture = Path(__file__).parent / 'fixtures/probe/ProbeJniChecks.java'
        result = subprocess.run(
            ['javac', '--release', '11', '-encoding', 'UTF-8', '-cp', dependencies,
             '-d', str(cls.root / 'classes'),
             str(WORKFLOWS / 'src/lightre/support/ProbeJni.java'), str(fixture)],
            text=True, capture_output=True, timeout=30)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def check_probe(self, scenario):
        result = subprocess.run(
            ['java', '-cp', self.classpath,
             'com.github.unidbg.linux.android.dvm.ProbeJniChecks', scenario],
            cwd=self.root, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_full_descriptors_create_usable_strings_arrays_and_objects(self):
        self.check_probe('descriptors')

    def test_getters_and_fields_preserve_identity_values_and_receiver_isolation(self):
        self.check_probe('state')

    def test_probe_only_recovers_unimplemented_calls_and_strict_preserves_failure(self):
        self.check_probe('errors')

    def test_each_synthetic_answer_retains_its_signature_and_reason(self):
        self.check_probe('evidence')

    def test_real_varargs_select_distinct_stable_android_services(self):
        self.check_probe('services')

    def test_placeholders_work_with_unidbgs_existing_java_implementations(self):
        self.check_probe('builtins')
