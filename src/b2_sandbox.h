#ifndef B2_SANDBOX_H
#define B2_SANDBOX_H

/* Child only, before running untrusted code. cwd must already be the private
 * workspace. The caller supplies only stdin (read-only), capture stdout/stderr,
 * setup-status fd 3 and root_fd (close-on-exec), and is responsible
 * for hard resource limits, timeout and exec with an explicit sterile envp.
 * Return 0 on success, -1 with errno on failure; never exec on failure. */
int b2_sandbox_enter(int root_fd);

/* Replace the child with the fixed Python bootstrap. It closes fd 3 after
 * reporting second-stage setup and before reading or executing script. */
int b2_sandbox_exec(const char *script);

#endif
