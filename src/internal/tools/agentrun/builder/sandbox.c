#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/agentrun/builder/sandbox.h"

#include <errno.h>

#if defined(__linux__) && defined(__x86_64__) && !defined(__ILP32__)
#include <asm/prctl.h>
#include <dirent.h>
#include <fcntl.h>
#include <linux/futex.h>
#include <seccomp.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

/* Stable prefix of the ABI 6 ruleset structure. Handle every filesystem
 * permission through IOCTL_DEV (ABI 5), TCP (ABI 4), and both IPC scopes
 * (ABI 6). Seccomp separately denies all socket/IPC operations. */
#define BUILD_LL_READ_FILE (UINT64_C(1) << 2)
#define BUILD_LL_READ_DIR (UINT64_C(1) << 3)
#define BUILD_LL_EXECUTE UINT64_C(1)
#define BUILD_LL_READ (BUILD_LL_READ_FILE | BUILD_LL_READ_DIR)

static int build_ll_rule(int rules, int fd, uint64_t access)
{
    struct {
        uint64_t allowed_access;
        int32_t parent_fd;
    } __attribute__((packed)) rule = {access, fd};
    return (int)syscall(SYS_landlock_add_rule, rules, 1, &rule, 0U);
}

static int build_runtime_fd(int dir, const char *name, int directory)
{
    int fd = openat(dir, name, O_CLOEXEC | O_NOFOLLOW |
                                (directory ? O_RDONLY | O_DIRECTORY : O_PATH));
    struct stat st;
    if (fd < 0)
        return -1;
    if (fstat(fd, &st) != 0) {
        int saved = errno;
        close(fd);
        errno = saved;
        return -1;
    }
    if (!(directory ? S_ISDIR(st.st_mode) : S_ISREG(st.st_mode)) ||
        st.st_uid != 0 || (st.st_mode & 0022)) {
        close(fd);
        errno = EPERM;
        return -1;
    }
    return fd;
}

static int build_runtime_rule(int rules, int dir, const char *name, uint64_t access,
                           int directory)
{
    int fd = build_runtime_fd(dir, name, directory);
    if (fd < 0)
        return -1;
    int rc = build_ll_rule(rules, fd, access);
    int saved = errno;
    close(fd);
    errno = saved;
    return rc;
}

static int build_runtime_rules(int rules)
{
    /* Deliberately fixed to the standalone port's host runtime layout. Do not
     * widen to /usr, /usr/lib, /etc, a discovered interpreter, or PATH. */
    struct stat canonical, alias;
    if (stat("/usr/bin/python3", &alias) != 0 ||
        lstat("/usr/bin/python3.14", &canonical) != 0)
        return -1;
    if (canonical.st_dev != alias.st_dev || canonical.st_ino != alias.st_ino) {
        errno = ENOTSUP;
        return -1;
    }
    if (build_runtime_rule(rules, AT_FDCWD, "/usr/bin/python3.14",
                        BUILD_LL_READ_FILE | BUILD_LL_EXECUTE, 0) != 0 ||
        build_runtime_rule(rules, AT_FDCWD, "/usr/lib/ld-linux-x86-64.so.2",
                        BUILD_LL_READ_FILE | BUILD_LL_EXECUTE, 0) != 0 ||
        build_runtime_rule(rules, AT_FDCWD, "/usr/lib/libpython3.14.so.1.0",
                        BUILD_LL_READ_FILE, 0) != 0 ||
        build_runtime_rule(rules, AT_FDCWD, "/usr/lib/libc.so.6",
                        BUILD_LL_READ_FILE, 0) != 0 ||
        build_runtime_rule(rules, AT_FDCWD, "/usr/lib/libm.so.6",
                        BUILD_LL_READ_FILE, 0) != 0 ||
        build_runtime_rule(rules, AT_FDCWD, "/usr/lib/libffi.so.8.5.3",
                        BUILD_LL_READ_FILE, 0) != 0)
        return -1;

    int stdlib = build_runtime_fd(AT_FDCWD, "/usr/lib/python3.14", 1);
    if (stdlib < 0)
        return -1;
    DIR *contents = fdopendir(stdlib);
    if (!contents) {
        int saved = errno;
        close(stdlib);
        errno = saved;
        return -1;
    }
    int rc = -1;
    if (build_ll_rule(rules, stdlib, BUILD_LL_READ_DIR) != 0)
        goto done;
    /* Importlib lists the stdlib directory. Reading files is separate: allow
     * root-owned top-level modules and explicit stdlib packages, not anything
     * under site-packages, dist-packages, or an interpreter's HOME. */
    static const char *const packages[] = {
        "__pycache__", "collections", "ctypes", "encodings", "importlib", "json",
        "lib-dynload", "pathlib", "re", "sysconfig", "urllib",
    };
    for (size_t i = 0; i < sizeof(packages) / sizeof(packages[0]); ++i) {
        if (build_runtime_rule(rules, stdlib, packages[i], BUILD_LL_READ, 1) != 0 &&
            (errno != ENOENT || strcmp(packages[i], "encodings") == 0))
            goto done;
    }
    unsigned count = 0;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(contents);
        if (!entry) {
            rc = errno ? -1 : 0;
            break;
        }
        if (++count > 512) {
            errno = E2BIG;
            break;
        }
        size_t n = strlen(entry->d_name);
        if (n > 3 && strcmp(entry->d_name + n - 3, ".py") == 0 &&
            build_runtime_rule(rules, stdlib, entry->d_name, BUILD_LL_READ_FILE, 0) != 0)
            break;
    }
done:;
    int saved = errno;
    closedir(contents);
    errno = saved;
    return rc;
}

static int build_landlock(int root_fd)
{
    long abi = syscall(SYS_landlock_create_ruleset, NULL, 0U, 1U);
    if (abi < 6) {
        if (abi >= 0)
            errno = ENOTSUP;
        return -1;
    }
    const uint64_t accesses[] = {UINT64_C(0xffff), 3, 3};
    int rules = (int)syscall(SYS_landlock_create_ruleset, accesses,
                             sizeof(accesses), 0U);
    if (rules < 0)
        return -1;
    int rc = build_ll_rule(rules, root_fd, BUILD_LL_READ);
    if (rc == 0)
        rc = build_runtime_rules(rules);
    if (rc == 0)
        rc = (int)syscall(SYS_landlock_restrict_self, rules, 0U);
    int saved = errno;
    close(rules);
    errno = saved;
    return rc;
}

static int build_seccomp(void)
{
    scmp_filter_ctx filter = seccomp_init(SCMP_ACT_ERRNO(EPERM));
    if (!filter) {
        errno = ENOMEM;
        return -1;
    }
    int rc = seccomp_attr_set(filter, SCMP_FLTATR_ACT_BADARCH, SCMP_ACT_KILL_PROCESS);
    if (rc != 0)
        goto done;
#define BUILD_ALLOW(name, count, ...) do {                                        \
    rc = seccomp_rule_add(filter, SCMP_ACT_ALLOW, SCMP_SYS(name), count,          \
                          ##__VA_ARGS__);                                      \
    if (rc != 0)                                                               \
        goto done;                                                             \
} while (0)
    /* No fork/clone, networking, shared IPC, device ioctl, signals to other
     * tasks, tracing, namespaces or changes to files or host process state.
     * Exec can only enter the Landlock-allowed system Python or ELF loader;
     * the domain is inherited and no privilege gains are permitted. */
    static const int calls[] = {
        SCMP_SYS(execve), SCMP_SYS(exit), SCMP_SYS(exit_group),
        SCMP_SYS(close), SCMP_SYS(read), SCMP_SYS(readv), SCMP_SYS(pread64),
        SCMP_SYS(lseek), SCMP_SYS(fstat), SCMP_SYS(newfstatat), SCMP_SYS(getdents64),
        SCMP_SYS(brk), SCMP_SYS(mprotect), SCMP_SYS(munmap), SCMP_SYS(mremap),
        SCMP_SYS(getcwd), SCMP_SYS(getpid), SCMP_SYS(getuid), SCMP_SYS(geteuid),
        SCMP_SYS(getgid), SCMP_SYS(getegid), SCMP_SYS(getrandom),
        SCMP_SYS(gettimeofday),
        SCMP_SYS(nanosleep), SCMP_SYS(rt_sigaction), SCMP_SYS(rt_sigprocmask),
        SCMP_SYS(rt_sigreturn), SCMP_SYS(sigaltstack), SCMP_SYS(set_tid_address),
        SCMP_SYS(set_robust_list), SCMP_SYS(rseq),
    };
    for (size_t i = 0; i < sizeof(calls) / sizeof(calls[0]); ++i) {
        rc = seccomp_rule_add(filter, SCMP_ACT_ALLOW, calls[i], 0);
        if (rc != 0)
            goto done;
    }
    /* O_PATH bypasses Landlock open permissions and is not needed by Python. */
    const uint64_t bad_open = O_ACCMODE | O_CREAT | O_EXCL | O_TRUNC |
                              O_PATH | (O_TMPFILE & ~O_DIRECTORY);
    BUILD_ALLOW(openat, 1, SCMP_A2(SCMP_CMP_MASKED_EQ, bad_open, 0));
    BUILD_ALLOW(mmap, 1, SCMP_A3(SCMP_CMP_MASKED_EQ, MAP_TYPE, MAP_PRIVATE));
    BUILD_ALLOW(prlimit64, 2, SCMP_A0(SCMP_CMP_EQ, 0), SCMP_A2(SCMP_CMP_EQ, 0));
    BUILD_ALLOW(arch_prctl, 1, SCMP_A0(SCMP_CMP_EQ, ARCH_SET_FS));
    BUILD_ALLOW(arch_prctl, 1, SCMP_A0(SCMP_CMP_EQ, ARCH_GET_FS));
    BUILD_ALLOW(futex, 1, SCMP_A1(SCMP_CMP_EQ, FUTEX_WAKE_PRIVATE));
    BUILD_ALLOW(futex, 1, SCMP_A1(SCMP_CMP_EQ, FUTEX_WAIT_PRIVATE));
    /* The trusted Python bootstrap is allowed to stack one stricter filter,
     * which removes this installing syscall before workspace code runs. */
    BUILD_ALLOW(seccomp, 2, SCMP_A0(SCMP_CMP_EQ, 1), SCMP_A1(SCMP_CMP_EQ, 0));
    static const int clocks[] = {CLOCK_REALTIME, CLOCK_MONOTONIC, CLOCK_MONOTONIC_RAW,
                                 CLOCK_BOOTTIME, CLOCK_PROCESS_CPUTIME_ID,
                                 CLOCK_THREAD_CPUTIME_ID};
    for (size_t i = 0; i < sizeof(clocks) / sizeof(clocks[0]); ++i) {
        BUILD_ALLOW(clock_gettime, 1, SCMP_A0(SCMP_CMP_EQ, (uint64_t)clocks[i]));
        BUILD_ALLOW(clock_nanosleep, 1, SCMP_A0(SCMP_CMP_EQ, (uint64_t)clocks[i]));
    }
    BUILD_ALLOW(fcntl, 1, SCMP_A1(SCMP_CMP_EQ, F_GETFD));
    BUILD_ALLOW(fcntl, 1, SCMP_A1(SCMP_CMP_EQ, F_GETFL));
    BUILD_ALLOW(fcntl, 2, SCMP_A1(SCMP_CMP_EQ, F_SETFD),
                       SCMP_A2(SCMP_CMP_EQ, FD_CLOEXEC));
    for (int fd = 1; fd <= 3; ++fd) {
        BUILD_ALLOW(write, 1, SCMP_A0(SCMP_CMP_EQ, (uint64_t)fd));
        BUILD_ALLOW(writev, 1, SCMP_A0(SCMP_CMP_EQ, (uint64_t)fd));
    }
    rc = seccomp_load(filter);
#undef BUILD_ALLOW
 done:
    seccomp_release(filter);
    if (rc == 0)
        return 0;
    errno = -rc;
    return -1;
}

int build_sandbox_enter(int root_fd)
{
    if (root_fd < 4 || geteuid() == 0) {
        errno = EPERM;
        return -1;
    }
    if (fcntl(root_fd, F_GETFD) != FD_CLOEXEC) {
        errno = EPERM;
        return -1;
    }
    struct stat root, cwd;
    if (fstat(root_fd, &root) != 0 || stat(".", &cwd) != 0)
        return -1;
    if (!S_ISDIR(root.st_mode) || root.st_dev != cwd.st_dev || root.st_ino != cwd.st_ino) {
        errno = EPERM;
        return -1;
    }
    if (prctl(PR_SET_NO_NEW_PRIVS, 1L, 0L, 0L, 0L) != 0 ||
        prctl(PR_SET_DUMPABLE, 0L, 0L, 0L, 0L) != 0 || build_landlock(root_fd) != 0)
        return -1;
    return build_seccomp();
}

/* Python initialization needs pathname stat, but workspace code does not.
 * The fixed literal is executed under the first filter with no user input,
 * user imports or credentials. Only after an irreversible second filter
 * succeeds do we open the one validated workspace script operand. Classic BPF
 * below refers to x86_64 seccomp_data.nr (offset 0) and x86_64 syscall numbers;
 * the first filter already enforces the architecture. There is no fallback. */
static const char build_python_bootstrap[] =
    "import os, sys\n"
    "try:\n"
    "    import ctypes as c\n"
    "    for name in ('pathlib', 'socket', 'subprocess', 'json'):\n"
    "        try: __import__(name)\n"
    "        except (ImportError, OSError): pass\n"
    "    class Insn(c.Structure):\n"
    "        _fields_ = [('code', c.c_uint16), ('jt', c.c_uint8),"
                          " ('jf', c.c_uint8), ('k', c.c_uint32)]\n"
    "    class Prog(c.Structure):\n"
    "        _fields_ = [('len', c.c_uint16), ('filter', c.POINTER(Insn))]\n"
    "    insns = (Insn * 6)(Insn(0x20, 0, 0, 0),"
    "        Insn(0x15, 3, 0, 262), Insn(0x15, 2, 0, 59),"
    "        Insn(0x15, 1, 0, 317), Insn(0x06, 0, 0, 0x7fff0000),"
    "        Insn(0x06, 0, 0, 0x00050001))\n"
    "    prog = Prog(len(insns), insns)\n"
    "    syscall = c.CDLL(None).syscall\n"
    "    syscall.restype = c.c_long\n"
    "    if syscall(c.c_long(317), c.c_uint(1), c.c_uint(0), c.byref(prog)) != 0:\n"
    "        raise RuntimeError()\n"
    "except BaseException:\n"
    "    os.write(3, b'\\x02')\n"
    "    os._exit(126)\n"
    "if os.write(3, b'\\x04') != 1: os._exit(126)\n"
    "os.close(3)\n"
    "script = sys.argv[1]\n"
    "sys.argv[:] = [script]\n"
    "with open(script, 'rb') as source:\n"
    "    code = compile(source.read(), script, 'exec')\n"
    "exec(code, {'__name__': '__main__', '__file__': script, '__package__': None})\n";

int build_sandbox_exec(const char *script)
{
    char *const argv[] = {"/usr/bin/python3", "-I", "-S", "-B", "-c",
                         (char *)build_python_bootstrap, (char *)script, NULL};
    char *const envp[] = {"LC_ALL=C", NULL};
    return execve(argv[0], argv, envp);
}
#else
int build_sandbox_exec(const char *script)
{
    (void)script;
    errno = ENOTSUP;
    return -1;
}

int build_sandbox_enter(int root_fd)
{
    (void)root_fd;
    errno = ENOTSUP;
    return -1;
}
#endif
