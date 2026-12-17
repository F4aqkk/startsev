CC ?= cc
CFLAGS ?= -O2 -Wall -Wextra -Wpedantic

.PHONY: all test clean
all: read_sessions

read_sessions: read_sessions.c
	$(CC) $(CFLAGS) -std=c11 $< -o $@

test: read_sessions
	python3 -m unittest discover -s tests -v

clean:
	rm -f read_sessions
