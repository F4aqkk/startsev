#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <time.h>
#include <unistd.h>
#include <utmpx.h>

int main(int argc, char **argv)
{
    const char *path = argc > 1 ? argv[1] : _PATH_UTMPX;
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd == -1) {
        perror(path);
        return 1;
    }
    close(fd);

    if (utmpxname(path) != 0) {
        perror(path);
        return 1;
    }

    puts("Пользователь\tТерминал\tВремя входа");
    setutxent();
    int exit_code = 0;
    for (;;) {
        errno = 0;
        const struct utmpx *entry = getutxent();
        if (entry == NULL) {
            if (errno != 0 && errno != ESRCH) {
                perror(path);
                exit_code = 1;
            }
            break;
        }
        if (entry->ut_type != USER_PROCESS || entry->ut_user[0] == '\0') {
            continue;
        }
        time_t seconds = entry->ut_tv.tv_sec;
        struct tm local;
        char date[48] = "?";
        if (localtime_r(&seconds, &local) != NULL) {
            strftime(date, sizeof date, "%Y-%m-%d %H:%M:%S %z", &local);
        }
        printf("%.*s\t%.*s\t%s\n",
               (int)sizeof entry->ut_user, entry->ut_user,
               (int)sizeof entry->ut_line, entry->ut_line, date);
    }
    endutxent();
    return exit_code;
}
