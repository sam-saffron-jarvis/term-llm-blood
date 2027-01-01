#ifndef TERM_MACOS_PRCTL_H
#define TERM_MACOS_PRCTL_H

#define PR_SET_PDEATHSIG 1
#define PR_SET_NO_NEW_PRIVS 38

/* PR_SET_PDEATHSIG starts a small watchdog process that signals the caller
 * when its parent exits. Like Linux's setting, it survives execve.
 * PR_SET_NO_NEW_PRIVS is accepted but has no macOS equivalent: a child can
 * still run a setuid program. Anything else fails with EINVAL. */
int term_mac_prctl(int option, unsigned long value);
#define prctl(option, value, ...) term_mac_prctl(option, (unsigned long)(value))

#endif
