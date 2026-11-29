#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <fcntl.h>
#include <unistd.h>

extern char **environ;
static pid_t child = -1;

static void forward(int sig) {
    if (child > 0) kill(child, sig);
}

int main(int argc, char **argv) {
    const char *home = getenv("HOME");
    if (!home) return 2;
    char bin[2048], log[2048];
    snprintf(bin, sizeof bin, "%s/.local/bin/nod", home);
    snprintf(log, sizeof log, "%s/Library/Logs/nod.log", home);

    char **args = calloc(argc + 1, sizeof *args);
    args[0] = bin;
    for (int i = 1; i < argc; i++) args[i] = argv[i];

    posix_spawn_file_actions_t fa;
    posix_spawn_file_actions_init(&fa);
    posix_spawn_file_actions_addopen(&fa, 1, log, O_WRONLY | O_CREAT | O_APPEND, 0644);
    posix_spawn_file_actions_adddup2(&fa, 1, 2);

    int sigs[] = {SIGTERM, SIGINT, SIGHUP, SIGUSR1, SIGUSR2};
    for (size_t i = 0; i < sizeof sigs / sizeof *sigs; i++) signal(sigs[i], forward);

    if (posix_spawn(&child, bin, &fa, NULL, args, environ) != 0) {
        perror(bin);
        return 127;
    }
    int status;
    while (waitpid(child, &status, 0) < 0) {}
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
