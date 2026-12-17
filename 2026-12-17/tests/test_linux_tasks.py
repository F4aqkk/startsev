import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
CLI = [sys.executable, str(ROOT / "linux_tasks.py")]


class LinuxTasksTest(unittest.TestCase):
    def run_task(self, *args, **kwargs):
        return subprocess.run(CLI + list(map(str, args)), capture_output=True,
                              text=True, timeout=10, **kwargs)

    def test_cpu(self):
        result = self.run_task("cpu-top", "--interval", 0.25, "--once", check=True)
        lines = result.stdout.splitlines()
        self.assertIn("CPU %", lines[0])
        self.assertEqual(len(lines[1:]), 3)
        loads = [float(line.split("\t")[1]) for line in lines[1:]]
        self.assertEqual(loads, sorted(loads, reverse=True))

    def test_memory(self):
        result = self.run_task("memory", check=True)
        for label in ("Всего", "Занято", "Доступно", "Свободно физически"):
            self.assertIn(label, result.stdout)

    def test_largest(self):
        result = self.run_task("largest", FIXTURES / "largest", 2, check=True)
        self.assertEqual([Path(line.split("\t")[1]).name for line in result.stdout.splitlines()],
                         ["large.txt", "small.txt"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "closed").mkdir(mode=0)
            try:
                result = self.run_task("largest", root, 1)
                if os.geteuid() != 0:
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("closed", result.stderr)
            finally:
                (root / "closed").chmod(0o700)

    def test_watch(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.Popen(CLI + ["watch", tmp], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
            try:
                self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                self.assertIn("Наблюдение", proc.stdout.readline().decode())
                sample = Path(tmp) / "test.txt"
                sample.write_text("data")
                sample.unlink()
                deadline = time.monotonic() + 5
                events = b""
                while "УДАЛЁН".encode() not in events:
                    ready, _, _ = select.select([proc.stdout], [], [], max(0, deadline - time.monotonic()))
                    self.assertTrue(ready, events)
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    self.assertTrue(chunk, events)
                    events += chunk
                proc.send_signal(signal.SIGTERM)
                stdout, stderr = proc.communicate(timeout=5)
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate()
            self.assertEqual(proc.returncode, 0, stderr)
            for event in ("СОЗДАН", "ИЗМЕНЁН", "УДАЛЁН"):
                self.assertIn(f"{event} 'test.txt'", (events + stdout).decode())

    def test_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.txt"
            shutil.copyfile(FIXTURES / "backup-source.txt", source)
            target = Path(tmp) / "backup"
            self.assertTrue(self.run_task("backup", source, target, check=True).stdout.startswith("COPY"))
            self.assertTrue(self.run_task("backup", source, target, check=True).stdout.startswith("SKIP"))
            initial = source.stat()
            os.utime(source, ns=(initial.st_atime_ns, initial.st_mtime_ns + 2_000_000_000))
            self.assertTrue(self.run_task("backup", source, target, check=True).stdout.startswith("COPY"))
            with source.open("ab") as output:
                output.write(b"\nsecond version\n")
            self.assertTrue(self.run_task("backup", source, target, check=True).stdout.startswith("COPY"))
            self.assertEqual((target / "copy").read_bytes(), source.read_bytes())
            operations = [line.split()[1] for line in (target / "backup.log").read_text().splitlines()]
            self.assertEqual(operations, ["COPY", "SKIP", "COPY", "COPY"])

    def test_system(self):
        result = self.run_task("system", check=True)
        self.assertIn(os.uname().release, result.stdout)
        self.assertIn(os.uname().nodename, result.stdout)
        self.assertIn("Средняя нагрузка", result.stdout)

    def test_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "utmp"
            with sample.open("wb") as output:
                subprocess.run(["utmpdump", "-r", str(FIXTURES / "sessions.txt")],
                               stdout=output, check=True, capture_output=False)
            result = self.run_task("sessions", sample, check=True)
            self.assertEqual(len(result.stdout.splitlines()), 2)
            self.assertIn("student\tpts/0\t2026-12-17", result.stdout)

    def test_fd_limit(self):
        result = self.run_task("fd-limit", "--limit", 32, check=True)
        self.assertIn("Последний дескриптор: 31", result.stdout)
        self.assertIn("EMFILE", result.stdout)
        self.assertIn("Закрыто: 29", result.stdout)

    def test_tee(self):
        data = (FIXTURES / "stdin.txt").read_bytes() + b"\0\xff"
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "output.txt"
            result = subprocess.run(CLI + ["tee", str(copy)], input=data, capture_output=True,
                                    timeout=5, check=True)
            self.assertEqual(result.stdout, data)
            self.assertEqual(copy.read_bytes(), data)
            result = self.run_task("tee", "/dev/full", input="text")
            self.assertEqual(result.stdout, "text")
            self.assertEqual(result.returncode, 1)
            self.assertIn("Ошибка записи", result.stderr)

    def test_count(self):
        result = self.run_task("count", "--", "cat", FIXTURES / "stdin.txt", check=True)
        self.assertIn("Строк: 2", result.stdout)
        self.assertIn("Слов: 4", result.stdout)
        result = self.run_task("count", "--", "sh", "-c", "printf 'one two'; exit 7")
        self.assertEqual(result.returncode, 7)
        self.assertIn("Строк: 0", result.stdout)
        self.assertIn("Слов: 2", result.stdout)
        result = self.run_task("count", "--", "sh", "-c", 'kill -TERM "$$"')
        self.assertEqual(result.returncode, 143)
        self.assertIn("сигналом 15", result.stderr)


if __name__ == "__main__":
    unittest.main()
