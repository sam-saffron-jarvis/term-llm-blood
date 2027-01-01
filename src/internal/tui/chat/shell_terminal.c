#define _POSIX_C_SOURCE 200809L
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <unistd.h>

// A job-controlling shell can put its own process group in the foreground.
// On a forced exit it does not hand it back, so even tcsetattr in chat fails.
// Block SIGTTOU on this thread only for the foreground handoff.
uint64_t term_chat_terminal_reclaim(void) {
    pid_t group = getpgrp();
    if (tcgetpgrp(STDIN_FILENO) == group) return 1;

    sigset_t block, previous;
    if (sigemptyset(&block) != 0 || sigaddset(&block, SIGTTOU) != 0 ||
        pthread_sigmask(SIG_BLOCK, &block, &previous) != 0) return 0;
    int result = tcsetpgrp(STDIN_FILENO, group);
    if (pthread_sigmask(SIG_SETMASK, &previous, NULL) != 0) return 0;
    return result == 0;
}
