#!/usr/bin/env python3
import argparse
import codecs
import ctypes
from datetime import datetime, timedelta
import errno
import fcntl
import heapq
import math
import os
from pathlib import Path
import resource
import select
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time


PROC = Path("/proc")
MIB = 1024 ** 2


def timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


# 1. Две выборки позволяют посчитать загрузку за интервал.
def cpu_sample():
    processes = {}
    for entry in PROC.iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            record = (entry / "stat").read_text(errors="replace")
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        name_start = record.index("(") + 1
        name_end = record.rindex(")")
        fields = record[name_end + 2:].split()
        pid = int(entry.name)
        start_ticks = int(fields[19])
        cpu_ticks = int(fields[11]) + int(fields[12])
        processes[(pid, start_ticks)] = (cpu_ticks, record[name_start:name_end])

    lines = (PROC / "stat").read_text().splitlines()
    # guest и guest_nice уже входят в user и nice.
    total_ticks = sum(map(int, lines[0].split()[1:9]))
    cpu_count = sum(line.startswith("cpu") for line in lines[1:])
    return total_ticks, cpu_count, processes


def cpu_top(args):
    previous_total, _, previous = cpu_sample()
    next_sample = time.monotonic() + args.interval
    while True:
        time.sleep(max(0, next_sample - time.monotonic()))
        total, cpu_count, current = cpu_sample()
        elapsed_ticks = total - previous_total
        print(f"[{timestamp()}] PID\tCPU %\tИМЯ")
        if elapsed_ticks > 0:
            loads = []
            for key, (ticks, name) in current.items():
                if key in previous:
                    delta_ticks = ticks - previous[key][0]
                    percent = 100 * cpu_count * delta_ticks / elapsed_ticks
                    loads.append((percent, key[0], name))
            for percent, pid, name in sorted(loads, key=lambda row: (-row[0], row[1]))[:3]:
                print(f"{pid}\t{percent:.2f}\t{name!r}")
        sys.stdout.flush()
        if args.once:
            return
        previous_total, previous = total, current
        next_sample += args.interval
        if next_sample < time.monotonic():
            next_sample = time.monotonic() + args.interval


# 2. MemAvailable учитывает память, которую ядро может освободить.
def human_memory(kib):
    if kib >= 1024 ** 2:
        return f"{kib / 1024 ** 2:.2f} ГиБ"
    return f"{kib / 1024:.2f} МиБ"


def memory(_args):
    info = {}
    for line in (PROC / "meminfo").read_text().splitlines():
        name, value = line.split(":", 1)
        info[name] = int(value.split()[0])
    total = info["MemTotal"]
    available = info.get("MemAvailable", info["MemFree"])
    print(f"Всего: {human_memory(total)}")
    print(f"Занято: {human_memory(total - available)}")
    print(f"Доступно: {human_memory(available)}")
    print(f"Свободно физически: {human_memory(info['MemFree'])}")


# 3. Храним в куче только N кандидатов.
def largest(args):
    candidates = []
    incomplete = False

    def report(error):
        nonlocal incomplete
        incomplete = True
        print(f"Пропущено: {error}", file=sys.stderr)

    if not stat.S_ISDIR(args.path.stat().st_mode):
        raise ValueError(f"Ожидался каталог: {args.path}")

    for folder, _, names in os.walk(args.path, onerror=report):
        for name in names:
            path = Path(folder) / name
            try:
                info = path.lstat()
            except OSError as error:
                report(error)
                continue
            if stat.S_ISREG(info.st_mode):
                item = (info.st_size, str(path))
                if len(candidates) < args.count:
                    heapq.heappush(candidates, item)
                else:
                    heapq.heappushpop(candidates, item)

    for size, path in sorted(candidates, key=lambda row: (-row[0], row[1])):
        print(f"{size / MIB:.6f} МиБ\t{path}")
    return int(incomplete)


# 4. События Linux inotify содержат заголовок и имя переменной длины.
INOTIFY_EVENT = struct.Struct("=iIII")
EVENTS = {
    0x00000100: "СОЗДАН",
    0x00000200: "УДАЛЁН",
    0x00000002: "ИЗМЕНЁН",
    0x00000040: "ПЕРЕМЕЩЁН ИЗ",
    0x00000080: "ПЕРЕМЕЩЁН В",
}
IN_ONLYDIR = 0x01000000
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000


def watch(args):
    libc = ctypes.CDLL(None, use_errno=True)
    init = libc.inotify_init1
    init.argtypes = [ctypes.c_int]
    add_watch = libc.inotify_add_watch
    add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    fd = init(os.O_NONBLOCK | os.O_CLOEXEC)
    if fd < 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))

    stopped = False

    def stop(_signal, _frame):
        nonlocal stopped
        stopped = True

    try:
        mask = sum(EVENTS) | IN_ONLYDIR
        if add_watch(fd, os.fsencode(args.path), mask) < 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), args.path)

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)
        print(f"Наблюдение: {args.path}", flush=True)
        while not stopped:
            ready, _, _ = select.select([fd], [], [], 0.25)
            if not ready:
                continue
            try:
                data = os.read(fd, 65536)
            except BlockingIOError:
                continue
            offset = 0
            while offset < len(data):
                _, event_mask, _, length = INOTIFY_EVENT.unpack_from(data, offset)
                offset += INOTIFY_EVENT.size
                name = os.fsdecode(data[offset:offset + length].split(b"\0", 1)[0])
                offset += length
                if event_mask & IN_Q_OVERFLOW:
                    print(f"{timestamp()} ОЧЕРЕДЬ ПЕРЕПОЛНЕНА", file=sys.stderr)
                if event_mask & IN_IGNORED:
                    raise OSError("Наблюдаемый каталог больше недоступен")
                for flag, label in EVENTS.items():
                    if event_mask & flag:
                        print(f"{timestamp()} {label} {name!r}", flush=True)
    finally:
        os.close(fd)


# 5. Сохраняем одну актуальную копию и заменяем её атомарно.
def signature(info):
    return info.st_size, info.st_mtime_ns


def update_backup(source, destination):
    with source.open("rb") as original:
        original_info = os.fstat(original.fileno())
        if not stat.S_ISREG(original_info.st_mode):
            raise ValueError("Источник должен быть обычным файлом")
        try:
            previous = destination.stat()
        except FileNotFoundError:
            previous = None
        if previous is not None and signature(previous) == signature(original_info):
            return "SKIP"

        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as copy:
            temp_path = Path(copy.name)
            try:
                shutil.copyfileobj(original, copy)
                if signature(os.fstat(original.fileno())) != signature(original_info):
                    raise OSError("Источник изменился во время копирования. Повторите запуск.")
                copy.flush()
                os.utime(copy.fileno(), ns=(original_info.st_atime_ns, original_info.st_mtime_ns))
                os.fsync(copy.fileno())
                os.replace(temp_path, destination)
            finally:
                temp_path.unlink(missing_ok=True)
    return "COPY"


def backup(args):
    source = args.source.resolve(strict=True)
    if not source.is_file():
        raise ValueError("Источник должен быть обычным файлом")
    args.directory.mkdir(parents=True, exist_ok=True)
    destination = args.directory / "copy"
    journal_path = args.directory / "backup.log"
    lock_path = args.directory / ".lock"
    for path in (destination, journal_path, lock_path):
        if path.exists() and source.samefile(path):
            raise ValueError(f"Источник совпадает со служебным файлом: {path}")

    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with journal_path.open("a", encoding="utf-8") as journal:
            try:
                operation = update_backup(source, destination)
            except (OSError, ValueError) as error:
                print(f"{timestamp()} ERROR {str(source)!r} {str(error)!r}", file=journal)
                raise
            print(f"{timestamp()} {operation} {str(source)!r}", file=journal)
    print(f"{operation}\t{destination}")


# 6. В /proc/stat строки cpuN описывают доступные системе логические ядра.
def system(_args):
    host = os.uname()
    up_seconds = int(float((PROC / "uptime").read_text().split()[0]))
    cores = sum(line.startswith("cpu") and line[3:4].isdigit()
                for line in (PROC / "stat").read_text().splitlines())
    averages = (PROC / "loadavg").read_text().split()[:3]
    print(f"Ядро: {host.sysname} {host.release}")
    print(f"Хост: {host.nodename}")
    print(f"Время работы: {timedelta(seconds=up_seconds)}")
    print(f"Логические ядра: {cores}")
    print(f"Средняя нагрузка (1, 5, 15 мин): {' / '.join(averages)}")


# 7. getutxent читает платформенный двоичный формат через glibc.
def sessions(args):
    helper = Path(__file__).resolve().with_name("read_sessions")
    if not helper.is_file():
        raise ValueError("Соберите программу чтения utmp командой make")
    command = [str(helper)]
    if args.file is not None:
        command.append(str(args.file))
    return subprocess.run(command, check=False).returncode


# 8. Временный лимит применяется только к процессу этой команды.
def fd_limit(args):
    original_soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    soft = original_soft
    if args.limit is not None:
        if soft != resource.RLIM_INFINITY and args.limit > soft:
            raise ValueError("--limit может только уменьшить текущий мягкий лимит")
        soft = args.limit
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))

    def format_limit(limit):
        return "без ограничений" if limit == resource.RLIM_INFINITY else str(limit)

    opened = []
    try:
        while True:
            try:
                opened.append(os.open(os.devnull, os.O_RDONLY))
            except OSError as error:
                failure = error
                break
    finally:
        for fd in reversed(opened):
            os.close(fd)
        if args.limit is not None:
            resource.setrlimit(resource.RLIMIT_NOFILE, (original_soft, hard))

    print(f"Мягкий лимит: {format_limit(original_soft)}")
    print(f"Жёсткий лимит: {format_limit(hard)}")
    print(f"Лимит опыта: {format_limit(soft)}")
    print(f"Открыто: {len(opened)}")
    print(f"Последний дескриптор: {opened[-1] if opened else 'нет'}")
    print(f"Ошибка: {errno.errorcode.get(failure.errno, failure.errno)} ({failure.strerror})")
    print(f"Закрыто: {len(opened)}")
    return int(failure.errno != errno.EMFILE)


# 9. Дублируем байты, включая двоичные данные.
def tee(args):
    failed = False
    with args.file.open("ab" if args.append else "wb", buffering=0) as output:
        destinations = [(sys.stdout.fileno(), "stdout"), (output.fileno(), str(args.file))]
        while destinations and (chunk := sys.stdin.buffer.read1(65536)):
            for fd, name in destinations[:]:
                try:
                    remaining = memoryview(chunk)
                    while remaining:
                        remaining = remaining[os.write(fd, remaining):]
                except OSError as error:
                    print(f"Ошибка записи ({name}): {error}", file=sys.stderr)
                    destinations.remove((fd, name))
                    failed = True
    return int(failed)


def silence_broken_stdout():
    with open(os.devnull, "wb") as sink:
        os.dup2(sink.fileno(), sys.stdout.fileno())


# 10. stdout дочернего процесса читаем через pipe до получения EOF.
def count_output(args):
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise ValueError("Укажите команду после --")

    lines = words = 0
    in_word = False
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    with subprocess.Popen(command, stdout=subprocess.PIPE, start_new_session=True) as child:
        try:
            for chunk in iter(lambda: child.stdout.read1(65536), b""):
                lines += chunk.count(b"\n")
                # Декодируем целые символы, сохраняя остаток многобайтного UTF-8.
                decoded = decoder.decode(chunk)
                split = decoded.split()
                if split:
                    words += len(split) - int(in_word and not decoded[0].isspace())
                if decoded:
                    in_word = not decoded[-1].isspace()
            if decoder.decode(b"", final=True) and not in_word:
                words += 1
            status = child.wait()
        except BaseException:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise

    print(f"Строк: {lines}")
    print(f"Слов: {words}")
    if status < 0:
        print(f"Команда завершена сигналом {-status}", file=sys.stderr)
        return 128 - status
    print(f"Код завершения: {status}")
    return status


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("ожидается целое число больше нуля")
    return number


def positive_seconds(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("ожидается положительное число секунд")
    return number


def build_parser():
    parser = argparse.ArgumentParser(description="Практическая работа по системным утилитам Linux")
    commands = parser.add_subparsers(dest="action", required=True)

    cpu = commands.add_parser("cpu-top", help="три процесса с наибольшей загрузкой")
    cpu.add_argument("--interval", type=positive_seconds, default=60)
    cpu.add_argument("--once", action="store_true")
    cpu.set_defaults(run=cpu_top)
    commands.add_parser("memory", help="сведения об оперативной памяти").set_defaults(run=memory)

    files = commands.add_parser("largest", help="N самых больших файлов")
    files.add_argument("path", type=Path)
    files.add_argument("count", type=positive_int)
    files.set_defaults(run=largest)

    watcher = commands.add_parser("watch", help="следить за изменениями в каталоге")
    watcher.add_argument("path", type=Path)
    watcher.set_defaults(run=watch)

    backup_parser = commands.add_parser("backup", help="обновить резервную копию файла")
    backup_parser.add_argument("source", type=Path)
    backup_parser.add_argument("directory", type=Path)
    backup_parser.set_defaults(run=backup)

    commands.add_parser("system", help="отчёт о системе").set_defaults(run=system)
    users = commands.add_parser("sessions", help="список сеансов из utmp или wtmp")
    users.add_argument("file", type=Path, nargs="?")
    users.set_defaults(run=sessions)

    limits = commands.add_parser("fd-limit", help="достичь лимита файловых дескрипторов")
    limits.add_argument("--limit", type=positive_int)
    limits.set_defaults(run=fd_limit)

    copier = commands.add_parser("tee", help="дублировать stdin в stdout и файл")
    copier.add_argument("file", type=Path)
    copier.add_argument("-a", "--append", action="store_true")
    copier.set_defaults(run=tee)

    counter = commands.add_parser("count", help="подсчитать строки и слова в выводе команды")
    counter.add_argument("command", nargs=argparse.REMAINDER)
    counter.set_defaults(run=count_output)
    return parser


def main():
    args = build_parser().parse_args()
    try:
        return args.run(args) or 0
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        silence_broken_stdout()
        return 1
    except (OSError, ValueError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
