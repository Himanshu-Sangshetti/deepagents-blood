/* PID 1 for an isolated agent: forward signals to the agent and report descendants left at its exit. */

#define _GNU_SOURCE

#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t child_pid = -1;

static void forward_signal(int signo) {
    int pid = child_pid;
    if (pid > 0) {
        kill(pid, signo);
    }
}

static void read_cmdline(const char *pid, char *out, size_t size) {
    char path[64];
    snprintf(path, sizeof(path), "/proc/%s/cmdline", pid);
    int fd = open(path, O_RDONLY);
    if (fd < 0) {
        out[0] = '\0';
        return;
    }
    ssize_t got = read(fd, out, size - 1);
    close(fd);
    if (got <= 0) {
        out[0] = '\0';
        return;
    }
    out[got] = '\0';
    for (ssize_t i = 0; i < got; i++) {
        if (out[i] == '\0') {
            out[i] = ' ';
        }
    }
    while (got > 0 && isspace((unsigned char)out[got - 1])) {
        out[--got] = '\0';
    }
}

static void read_comm(const char *pid, char *out, size_t size) {
    char path[64];
    snprintf(path, sizeof(path), "/proc/%s/comm", pid);
    int fd = open(path, O_RDONLY);
    if (fd < 0) {
        out[0] = '\0';
        return;
    }
    ssize_t got = read(fd, out, size - 1);
    close(fd);
    if (got <= 0) {
        out[0] = '\0';
        return;
    }
    out[got] = '\0';
    while (got > 0 && isspace((unsigned char)out[got - 1])) {
        out[--got] = '\0';
    }
}

static int is_zombie(const char *pid) {
    char path[64];
    char buf[512];
    snprintf(path, sizeof(path), "/proc/%s/stat", pid);
    int fd = open(path, O_RDONLY);
    if (fd < 0) {
        return 1;
    }
    ssize_t got = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    if (got <= 0) {
        return 1;
    }
    buf[got] = '\0';
    char *close_paren = strrchr(buf, ')');
    return close_paren == NULL || close_paren[1] != ' ' || close_paren[2] == 'Z';
}

static int collect_leftovers(char *buffer, size_t size) {
    while (waitpid(-1, NULL, WNOHANG) > 0) {
    }
    size_t used = 0;
    int count = 0;
    DIR *dir = opendir("/proc");
    if (dir != NULL) {
        struct dirent *entry;
        while ((entry = readdir(dir)) != NULL) {
            const char *name = entry->d_name;
            if (!isdigit((unsigned char)name[0])) {
                continue;
            }
            if (strcmp(name, "1") == 0) {
                continue;
            }
            if (is_zombie(name)) {
                continue;
            }
            char line[1024];
            read_cmdline(name, line, sizeof(line));
            if (line[0] == '\0') {
                read_comm(name, line, sizeof(line));
            }
            if (line[0] == '\0') {
                continue;
            }
            int written = snprintf(buffer + used, size - used, "%s\n", line);
            if (written > 0 && (size_t)written < size - used) {
                used += (size_t)written;
                count++;
            }
        }
        closedir(dir);
    }
    return count;
}

static void scan_leftovers(const char *report) {
    int fd = open(report, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) {
        return;
    }
    static char first[1024 * 1024];
    static char second[1024 * 1024];
    first[0] = '\0';
    second[0] = '\0';
    if (collect_leftovers(first, sizeof(first)) > 0) {
        struct timespec pause = {0, 5000000};
        nanosleep(&pause, NULL);
        collect_leftovers(second, sizeof(second));
        const char *lines = second[0] != '\0' ? second : first;
        ssize_t ignored = write(fd, lines, strlen(lines));
        (void)ignored;
    }
    close(fd);
}

int main(int argc, char **argv) {
    if (argc < 4 || strcmp(argv[2], "--") != 0) {
        fprintf(stderr, "e2e-init: usage: init LEFT-OVER-FILE -- COMMAND...\n");
        return 2;
    }
    const char *report = argv[1];
    char **command = &argv[3];
    pid_t pid = fork();
    if (pid < 0) {
        return 127;
    }
    if (pid == 0) {
        signal(SIGINT, SIG_DFL);
        signal(SIGTERM, SIG_DFL);
        signal(SIGHUP, SIG_DFL);
        signal(SIGQUIT, SIG_DFL);
        execvp(command[0], command);
        _exit(127);
    }
    child_pid = pid;
    struct sigaction action;
    memset(&action, 0, sizeof(action));
    action.sa_handler = forward_signal;
    sigemptyset(&action.sa_mask);
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGTERM, &action, NULL);
    sigaction(SIGHUP, &action, NULL);
    sigaction(SIGQUIT, &action, NULL);
    int status = 0;
    for (;;) {
        pid_t done = waitpid(pid, &status, 0);
        if (done == pid) {
            break;
        }
        if (done < 0 && errno != EINTR) {
            status = 0;
            break;
        }
    }
    child_pid = -1;
    scan_leftovers(report);
    if (WIFEXITED(status)) {
        return WEXITSTATUS(status);
    }
    if (WIFSIGNALED(status)) {
        return 128 + WTERMSIG(status);
    }
    return 1;
}
