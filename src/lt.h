#pragma once
#include <limits.h>
#include <jansson.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdint.h>
#include <sys/types.h>
// All tool handlers: args borrowed, return malloc UTF-8 on success; NULL on
// error, *err static safe message. No output to stdout. Parent gates calls.
typedef char *(*LtTool)(json_t *args,const char **err);
#define LT_TOOL(n) char *lt_##n(json_t *args,const char **err)
LT_TOOL(read_file); LT_TOOL(write_file); LT_TOOL(edit_file); LT_TOOL(unified_diff);
LT_TOOL(glob); LT_TOOL(grep); LT_TOOL(shell); LT_TOOL(ask_user);
LT_TOOL(view_image); LT_TOOL(show_media); LT_TOOL(inspect_media); LT_TOOL(image_generate);
LT_TOOL(manage_workspace); LT_TOOL(run_agent_script); LT_TOOL(initiate_handover);
int lt_validate(json_t *schema, json_t *args, const char **err);
int lt_validate_name(json_t *name, const char **err);
enum { LT_AGENT_SLOT_LIMIT = 32, LT_CHAT_AGENT_DEADLINE = 120, LT_CHAT_AGENT_WAIT_LIMIT = 30 };
char *lt_agents(const char *name,json_t *args,bool child_read,unsigned spawn_cap,unsigned workspace,const char **err);
char *lt_agent_note(const char *name,json_t *args,bool child_read,unsigned spawn_cap,
                    unsigned workspace,unsigned readers,const char **err);
char *lt_agent_name(const char *name,json_t *args,unsigned spawn_cap,unsigned workspace,const char **err);
char *lt_agent_scope(const char *name,json_t *args,unsigned spawn_cap,unsigned workspace,const char **err);
bool lt_agents_idle(void);
// Private interactive dispatch: caller enforces the worker session and schema.
// name/model/scope discover a target; note pins approval; confirmed consumes it.
char *background_agent_tool(const char *op, const char *name, json_t *args, unsigned spawn_cap,
                    unsigned workspace, unsigned readers, const char **err);
void background_agent_reset(void);
void lt_agents_close(void);
void lt_agent_forget(void);
extern const char *lt_provider, *lt_config; // selected provider:model and absolute explicit config (or empty)
extern char *lt_persona; // NULL or malloc name of current agent
extern char *lt_system; // NULL or malloc system prompt, injected by host on handover
static inline const char *lt_str(json_t *o,const char *key){return json_string_value(json_object_get(o,key));}
static inline long lt_int(json_t *o,const char *key,long fallback){json_t *v=json_object_get(o,key);return json_is_integer(v)?json_integer_value(v):fallback;}
// File helpers below return malloc'd values. Paths always cwd-relative or absolute in explicitly granted roots.
char *lt_path(const char *path,bool writing,bool missing_ok,const char **err); // canonical absolute, no symlink traversal
char *lt_load(const char *path,size_t limit,size_t *len,const char **err); // regular file, binary safe, extra NUL
int lt_save(const char *path,const char *bytes,size_t len,const char **err); // create parents, atomic regular files, 0 success
void lt_workspace_close(void);

// Child read scope: pin returns an owned directory fd and malloc'd absolute
// path; open returns an owned read fd. On failure both return -1 with safe *err.
bool lt_child_same_directory(int a,int b);
bool lt_child_root_valid(int rootfd,const char *root);
int lt_child_pin(const char *cwd,char **absolute,const char **err);
int lt_child_open_read(int rootfd,const char *root,const char *path,const char **err);
// Scoped mode snapshots the active config/token identities before read tools.
// True for protected config paths or when their protection cannot be checked.
void lt_config_child_protect_init(void);
bool lt_config_read_protected(const char *absolute,int inode);

// Pure previews: byte lengths bound reads from borrowed buffers; label is a
// borrowed NUL-terminated string, never a path to open. Return malloc'd text
// to free, with *out_n excluding any terminator (0 is valid empty output), or
// NULL on failure with *err set to a borrowed static safe message. No writes.
char *lt_edit_exact(const char *src,size_t n,const char *old,size_t old_n,const char *replacement,size_t replacement_n,size_t *out_n,const char **err);
char *lt_diff_preview(const char *label,const char *src,size_t n,const char *patch,size_t patch_n,size_t *out_n,const char **err);

// Snapshot: path is borrowed and must name an existing write-scoped regular
// single-link file. Open reads at most limit original bytes and returns an
// owned handle and a separate malloc'd *original (free it), with *len the
// byte count (0 for an empty file). NULL means failure. Close releases the
// handle; save borrows len bytes (0 is valid), leaves the handle owned by the
// caller, and returns 0 on success, nonzero on failure. Open/save failures
// set *err to a borrowed static safe message.
typedef struct LtEditSnapshot LtEditSnapshot;
char *lt_edit_context_load(const char *path,size_t limit,size_t *len,const char **err);
LtEditSnapshot *lt_snapshot_open(const char *path,size_t limit,char **original,size_t *len,const char **err);
int lt_snapshot_save(LtEditSnapshot *snap,const char *bytes,size_t len,const char **err);
// Same pinned inode, including different literal spellings of the same file.
bool lt_snapshot_same(const LtEditSnapshot *a,const LtEditSnapshot *b);
// Coordinated save of 1–8 distinct borrowed snapshots. NULL bytes[i] leaves
// that file unchanged but checks for conflicts; non-NULL may have zero length.
// Per-file exchanges are atomic; on failure restoration is best effort.
int lt_snapshot_save_batch(LtEditSnapshot *const *snaps,const char *const *bytes,
                           const size_t *lens,size_t count,const char **err);
void lt_snapshot_close(LtEditSnapshot *snap);

// subprocess: argv[0] absolute; returns 0 if launched and reaped even on nonzero exit.
// input NULL = /dev/null; env JSON object overrides or NULL. Output captured malloc strings, never raw terminal.
int lt_exec(char *const argv[],const char *cwd,json_t *env,const char *input,int seconds,size_t limit,char **out,char **errors,int *status,const char **err);
// multimodal: append one image to pending tool result (MIME type + bytes copied). Returns 0 on success.
int lt_attach(const char *mime,const unsigned char *data,size_t len,const char **err);
// Named local profiles: builtin 'developer','default' or ~/.config/term-llm/agents/NAME/system.md only.
char *lt_profile(const char *name,const char **err);
// Async jobs: process group, pipe out nonblocking combined output; input via tmpfile. Return pid or -1.
pid_t lt_child(const char *prompt,const char *system,const char *cwd,int *outfd,const char **err);
// Ordinary child: rootfd is borrowed (-1 for tool-less). On success the caller
// owns both nonblocking read ends. The profile's effective read ceiling is
// reported by the child only after startup validation, before any request.
pid_t lt_child_agent(const char *prompt,const char *name,const char *cwd,int rootfd,bool delegated,unsigned workspace,
                    int *outfd,int *progressfd,bool *readable,const char **err);
// Background child: borrowed anchor, selector and steering fd; returned read
// ends are owned and nonblocking. No provider request before startup validation.
pid_t background_child_launch(const char *prompt, const char *name, const char *cwd, int anchor,
                      unsigned workspace, const char *selector, int steerfd,
                      int *outfd, int *progressfd, int *readyfd, const char **err);
// Private launch mode: 0 parent, 1 tool-less child, 2 read child,
// 3 tool-less chat delegation child, 4 approved workspace child, -1 invalid.
unsigned lt_workspace_readers(const char *csv); // only a nonempty canonical subset
unsigned lt_workspace_reader(const char *name);
const char *lt_workspace_csv(unsigned readers);
const char *lt_child_tools(void); // immutable launch ceiling; NULL if invalid
bool lt_child_workspace_valid(void);
int lt_child_mode(void);
const char *lt_child_base(const char *proposed);
bool lt_child_ready(bool readable);
void lt_child_progress(char event);
const char *lt_img_root(void); // borrowed, valid for the opened native transport
extern const char *lt_base, *lt_proxy; // parent snapshot of transport base and optional proxy root

void lt_exec_fd_path(int fd,char path[PATH_MAX]); // empty if the inode has no usable name
int lt_exec_profile(int fd,char *const argv[],int seconds,size_t limit,char **out,char **errors,int *status,const char **err);
