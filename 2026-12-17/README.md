# 2026-12-17 — системные утилиты Linux

Практическая работа по заданию Старцева П. А. Решения доступны как десять команд в `linux_tasks.py`. Нужны Linux с glibc, Python 3.8+, компилятор C и Make.

```bash
cd 2026-12-17
make
python3 linux_tasks.py --help
```

| № | Команда | Что проверяет |
|---|---|---|
| 1 | `python3 linux_tasks.py cpu-top` | Каждые 60 секунд выводит три процесса по приросту счётчиков в `/proc`. Первый вывод через 60 секунд. Загрузка одного ядра равна 100%. Для быстрой проверки используйте `cpu-top --interval 1 --once`. |
| 2 | `python3 linux_tasks.py memory` | Читает `/proc/meminfo`. Показывает общий объём RAM, занятую, доступную и физически свободную память в МиБ или ГиБ. Занятая память равна разнице между общим и доступным объёмом. |
| 3 | `python3 linux_tasks.py largest fixtures/largest 2` | Рекурсивно находит два самых больших обычных файла, выводит пути и размеры в МиБ. Пропущенные из-за ошибок пути выводятся в stderr, а оставшиеся результаты сохраняются. |
| 4 | `python3 linux_tasks.py watch "$demo/watch"` | Через inotify печатает время, тип события и имя файла. Следит за содержимым указанного каталога. Сигналы SIGINT и SIGTERM завершают программу с закрытием дескриптора. |
| 5 | `python3 linux_tasks.py backup "$demo/source.txt" "$demo/backup"` | Обновляет файл `copy` при изменении размера или времени модификации. В `backup.log` записывает событие с отметкой времени. Для каждого исходного файла используйте свой каталог бэкапа. |
| 6 | `python3 linux_tasks.py system` | Выводит версию ядра, хост, время работы, число логических ядер и среднюю нагрузку за 1, 5 и 15 минут через uname и `/proc`. |
| 7 | `python3 linux_tasks.py sessions` | Читает текущие входы из utmp. С аргументом `/var/log/wtmp` читает историю входов. Выводит имя, терминал и местное время входа. |
| 8 | `python3 linux_tasks.py fd-limit` | Читает мягкий и жёсткий лимиты, открывает `/dev/null` до ошибки, показывает последний дескриптор и освобождает все открытые дескрипторы. Для быстрого опыта используйте `fd-limit --limit 64`. |
| 9 | `python3 linux_tasks.py tee "$demo/output.txt" < fixtures/stdin.txt` | Одновременно пишет байты в stdout и файл. Ключ `-a` дописывает данные. Ошибки записи выводятся в stderr. |
| 10 | `python3 linux_tasks.py count -- cat fixtures/stdin.txt` | Запускает команду с аргументами и читает stdout через pipe. Считает переводы строки и слова, ограниченные пробельными символами, и возвращает код дочернего процесса. |

## Проверка на подготовленных файлах

Файлы лежат в `fixtures/`. Изменяемые файлы копируйте в отдельную временную папку.

```bash
demo=$(mktemp -d)
mkdir "$demo/watch"
cp fixtures/backup-source.txt "$demo/source.txt"

python3 linux_tasks.py backup "$demo/source.txt" "$demo/backup" # COPY
python3 linux_tasks.py backup "$demo/source.txt" "$demo/backup" # SKIP
printf 'Вторая версия\n' >> "$demo/source.txt"
python3 linux_tasks.py backup "$demo/source.txt" "$demo/backup" # COPY
cat "$demo/backup/backup.log"
```

Проверка inotify на том же временном каталоге.

```bash
python3 linux_tasks.py watch "$demo/watch" &
watcher=$!
sleep 1
touch "$demo/watch/test.txt"
printf 'Изменение\n' > "$demo/watch/test.txt"
rm "$demo/watch/test.txt"
sleep 1
kill -TERM "$watcher"
wait "$watcher"
```

На Linux без системного utmp для проверки можно создать свой файл через `utmpdump` из util-linux и передать его команде `sessions`.

```bash
utmpdump -r fixtures/sessions.txt > "$demo/utmp"
python3 linux_tasks.py sessions "$demo/utmp"
```

Для автоматической проверки всех десяти команд установите `utmpdump` и выполните `make test`.
