#pragma once
#include <limits.h>
#include <jansson.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdint.h>
#include <sys/types.h>
// All tool handlers: args borrowed, return malloc UTF-8 on success; NULL on
// error, *err static safe message. No output to stdout. Parent gates calls.
typedef char *(*ToolHandler)(json_t *args,const char **err);
#define TOOL_HANDLER(n) char *tool_##n(json_t *args,const char **err)
TOOL_HANDLER(read_file); TOOL_HANDLER(write_file); TOOL_HANDLER(edit_file); TOOL_HANDLER(unified_diff);
TOOL_HANDLER(glob); TOOL_HANDLER(grep); TOOL_HANDLER(shell); TOOL_HANDLER(ask_user);
TOOL_HANDLER(view_image); TOOL_HANDLER(show_media); TOOL_HANDLER(inspect_media); TOOL_HANDLER(image_generate);
TOOL_HANDLER(manage_workspace); TOOL_HANDLER(run_agent_script); TOOL_HANDLER(initiate_handover);
int tool_validate(json_t *schema, json_t *args, const char **err);
int tool_validate_name(json_t *name, const char **err);
enum { TOOL_AGENT_SLOT_LIMIT = 32, TOOL_CHAT_AGENT_DEADLINE = 120, TOOL_CHAT_AGENT_WAIT_LIMIT = 30 };
char *tool_agents(const char *name,json_t *args,bool child_read,unsigned spawn_cap,unsigned workspace,const char **err);
char *tool_agent_note(const char *name,json_t *args,bool child_read,unsigned spawn_cap,
                    unsigned workspace,unsigned readers,const char **err);
char *tool_agent_name(const char *name,json_t *args,unsigned spawn_cap,unsigned workspace,const char **err);
char *tool_agent_scope(const char *name,json_t *args,unsigned spawn_cap,unsigned workspace,const char **err);
bool tool_agents_idle(void);
// Private interactive dispatch: caller enforces the worker session and schema.
// name/model/scope discover a target; note pins approval; confirmed consumes it.
char *background_agent_tool(const char *op, const char *name, json_t *args, unsigned spawn_cap,
                    unsigned workspace, unsigned readers, const char **err);
void background_agent_reset(void);
void tool_agents_close(void);
void tool_agent_forget(void);
extern const char *tool_provider, *tool_config; // selected provider:model and absolute explicit config (or empty)
extern char *tool_persona; // NULL or malloc name of current agent
extern char *tool_system; // NULL or malloc system prompt, injected by host on handover
static inline const char *tool_str(json_t *o,const char *key){return json_string_value(json_object_get(o,key));}
static inline long tool_int(json_t *o,const char *key,long fallback){json_t *v=json_object_get(o,key);return json_is_integer(v)?json_integer_value(v):fallback;}
// File helpers below return malloc'd values. Paths always cwd-relative or absolute in explicitly granted roots.
char *tool_path(const char *path,bool writing,bool missing_ok,const char **err); // canonical absolute, no symlink traversal
char *tool_shell_directory(const char *path,const char **err); // validates cwd for an independently approved shell call
char *tool_load(const char *path,size_t limit,size_t *len,const char **err); // regular file, binary safe, extra NUL
int tool_save(const char *path,const char *bytes,size_t len,const char **err); // create parents, atomic regular files, 0 success
void tool_workspace_close(void);
// UI-only metadata for the immediately preceding file mutation; never part of
// a provider's tool result. Take transfers ownership (NULL for no diff).
#define TOOL_FILE_DIFF_LIMIT (20u * 1024u)
char *tool_file_diff_take(void);
void tool_file_diff_set(const char *path,const char *before,size_t before_n,
                        const char *after,size_t after_n,size_t line,bool created);
bool tool_edit_missing(const char *absolute); // requires successful write-scoped path resolution
// Read-only scope an agent profile declares (read.dirs), and `workspace: none`,
// which stops the current directory being readable by itself.
bool tool_workspace_read_grant(const char *dir,const char **err);
void tool_workspace_hide_cwd(void);
bool tool_workspace_chat_bind(const char *dir, const char **err);
bool tool_workspace_chat_bound(void);
void tool_workspace_require_confirmation(void);
bool tool_workspace_child_pending(const char *input,bool writing);
void tool_workspace_child_exact(bool enabled);
// An agent's spawn.allowed_agents (NULL: any) and spawn.max_parallel (0: none).
bool tool_agents_limit(json_t *names,unsigned parallel);
bool tool_agent_permitted(json_t *args,const char **err); // spawn_agent/queue_agent arguments

// Child read scope: pin returns an owned directory fd and malloc'd absolute
// path; open returns an owned read fd. On failure both return -1 with safe *err.
bool tool_child_same_directory(int a,int b);
bool tool_child_root_valid(int rootfd,const char *root);
int tool_child_pin(const char *cwd,char **absolute,const char **err);
int tool_private_child_pin(const char *cwd,const char **err); // root or a verified descendant, never follows symlinks
int tool_child_open_read(int rootfd,const char *root,const char *path,const char **err);
// Scoped mode snapshots the active config/token identities before read tools.
// True for protected config paths or when their protection cannot be checked.
void tool_config_child_protect_init(void);
bool tool_config_read_protected(const char *absolute,int inode);

// Pure previews: byte lengths bound reads from borrowed buffers; label is a
// borrowed NUL-terminated string, never a path to open. Return malloc'd text
// to free, with *out_n excluding any terminator (0 is valid empty output), or
// NULL on failure with *err set to a borrowed static safe message. No writes.
char *tool_edit_exact(const char *src,size_t n,const char *old,size_t old_n,const char *replacement,size_t replacement_n,size_t *out_n,const char **err);
char *tool_diff_preview(const char *label,const char *src,size_t n,const char *patch,size_t patch_n,size_t *out_n,const char **err);

// Snapshot: path is borrowed and must name an existing write-scoped regular
// single-link file. Open reads at most limit original bytes and returns an
// owned handle and a separate malloc'd *original (free it), with *len the
// byte count (0 for an empty file). NULL means failure. Close releases the
// handle; save borrows len bytes (0 is valid), leaves the handle owned by the
// caller, and returns 0 on success, nonzero on failure. Open/save failures
// set *err to a borrowed static safe message.
typedef struct ToolEditSnapshot ToolEditSnapshot;
char *tool_edit_context_load(const char *path,size_t limit,size_t *len,const char **err);
ToolEditSnapshot *tool_snapshot_open(const char *path,size_t limit,char **original,size_t *len,const char **err);
int tool_snapshot_save(ToolEditSnapshot *snap,const char *bytes,size_t len,const char **err);
// Same pinned inode, including different literal spellings of the same file.
bool tool_snapshot_same(const ToolEditSnapshot *a,const ToolEditSnapshot *b);
// Coordinated save of 1–8 distinct borrowed snapshots. NULL bytes[i] leaves
// that file unchanged but checks for conflicts; non-NULL may have zero length.
// Per-file exchanges are atomic; on failure restoration is best effort.
int tool_snapshot_save_batch(ToolEditSnapshot *const *snaps,const char *const *bytes,
                           const size_t *lens,size_t count,const char **err);
void tool_snapshot_close(ToolEditSnapshot *snap);

// subprocess: argv[0] absolute; returns 0 if launched and reaped even on nonzero exit.
// input NULL = /dev/null; env JSON object overrides or NULL. Output captured malloc strings, never raw terminal.
int tool_exec(char *const argv[],const char *cwd,json_t *env,const char *input,int seconds,size_t limit,char **out,char **errors,int *status,const char **err);

// Capture stdout until stop_line returns true (exclude that line) or the
// byte budget expires (exclude the partial line). Reap before returning.
typedef bool (*ToolExecStopLine)(const char *line, size_t len, void *context);
int tool_exec_lines(char *const argv[],const char *cwd,int seconds,size_t limit,
                    ToolExecStopLine stop_line,void *context,char **out,char **errors,int *status,const char **err);

typedef struct {
    char *out, *errors;
    int status;
    bool timed_out, canceled, truncated[2];
} ToolShellCapture;
void tool_exec_watch_terminal(int fd);
void tool_exec_private_scope(void); // only after private worker launch has been validated
int tool_exec_capture_shell(const char *command,const char *cwd,json_t *env,int seconds,
                            size_t limit,ToolShellCapture *capture,const char **err);
// Same capture, with a subprocess supervisor that kills its own group if
// the CLI dies, used by admitted asynchronous Code Mode shell calls.
int tool_exec_capture_supervised_shell(const char *command,const char *cwd,json_t *env,int seconds,
                                       size_t limit,ToolShellCapture *capture,const char **err);
struct cm_shell_job;
struct cm_shell_job **cm_bridge_shell_slot(void); // borrowed, only during approved bridge dispatch
bool cm_shell_ready(const struct cm_shell_job *job);
const char *cm_shell_reply(const struct cm_shell_job *job);
void cm_shell_cancel(struct cm_shell_job *job);
void cm_shell_close(struct cm_shell_job *job);
// multimodal: append one image to pending tool result (MIME type + bytes copied). Returns 0 on success.
int tool_attach(const char *mime,const unsigned char *data,size_t len,const char **err);
// Named local profiles: builtin 'developer','default' or ~/.config/term-llm/agents/NAME/system.md only.
char *tool_profile(const char *name,const char **err);
// Async jobs: process group, pipe out nonblocking combined output; input via tmpfile. Return pid or -1.
pid_t tool_child(const char *prompt,const char *system,const char *cwd,int *outfd,const char **err);
// Ordinary child: rootfd is borrowed (-1 for tool-less). On success the caller
// owns both nonblocking read ends. The profile's effective read ceiling is
// reported by the child only after startup validation, before any request.
pid_t tool_child_agent(const char *prompt,const char *name,const char *cwd,int rootfd,bool delegated,unsigned workspace,
                    int *outfd,int *progressfd,bool *readable,const char **err);
// Background child: borrowed anchor, selector and steering fd; returned read
// ends are owned and nonblocking. No provider request before startup validation.
pid_t background_child_launch(const char *prompt, const char *name, const char *cwd, int anchor,
                      unsigned workspace, const char *selector, int steerfd,
                      int *outfd, int *progressfd, int *readyfd, const char **err);
// Private launch mode: 0 parent, 1 tool-less child, 2 read child,
// 3 tool-less chat delegation child, 4 approved workspace child, -1 invalid.
unsigned tool_workspace_readers(const char *csv); // only a nonempty canonical subset
unsigned tool_workspace_reader(const char *name);
const char *tool_workspace_csv(unsigned readers);
const char *tool_child_tools(void); // immutable launch ceiling; NULL if invalid
bool tool_child_workspace_valid(void);
int tool_child_mode(void);
bool tool_child_approval_available(void);
bool tool_child_take_approval(json_t *call);
const char *tool_child_base(const char *proposed);
bool tool_child_ready(bool readable);
void tool_child_progress(char event);
const char *tool_img_root(void); // borrowed, valid for the opened native transport
extern const char *tool_base, *tool_proxy; // parent snapshot of transport base and optional proxy root

void tool_exec_fd_path(int fd,char path[PATH_MAX]); // empty if the inode has no usable name
int tool_exec_profile(int fd,char *const argv[],int seconds,size_t limit,char **out,char **errors,int *status,const char **err);
