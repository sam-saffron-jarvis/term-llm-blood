#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"
#include "internal/tools/media.h"
#include "internal/tools/workspace/read.h"
#include "internal/agents/profile/tool_dispatch.h"
#include "internal/guardian/guardian.h"
#include "internal/codemode/code.h"
#include "internal/tools/catalog.inc"
#include "internal/search/search.h"
#include "internal/mcp/mcp.h"
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <termios.h>

const char *tool_provider, *tool_config, *tool_base, *tool_proxy;
char *tool_system, *tool_persona;
static json_t *enabled;
static bool child_read, advanced;
static unsigned spawn_cap, workspace;

// A second action requires a new decision, not a queued keystroke from the last one.
uint64_t term_local_prompt(void) {
    return tcflush(STDIN_FILENO, TCIFLUSH)==0 ? 1 : 0;
}
static const char *local_text(json_t *req,const char *key) {
    json_t *value=json_object_get(req,key);
    const char *s=json_string_value(value);
    return s && strlen(s)==json_string_length(value) ? s : NULL;
}
#include "internal/tools/chat_memory_host.inc"

static bool agent_launch(const char *name) {
    return name && (!strcmp(name,"spawn_agent") || !strcmp(name,"continue_agent"));
}
static bool foreground_agent_tool(const char *name) {
    return agent_launch(name) || !strcmp(name,"wait_agent") || !strcmp(name,"list_agents") || !strcmp(name,"cancel_agent");
}
static bool foreground_agent_schema(const char *name,json_t *fn,json_t *schema) {
    if(!agent_launch(name))return true;
    bool spawn=!strcmp(name,"spawn_agent");
    json_t *props=json_object_get(schema,"properties");
    if(spawn) {
        if(workspace) {
            json_t *cwd=json_object_get(props,"cwd");
            if(!cwd || json_object_set_new(cwd,"description",json_string(
                "Optional existing relative subdirectory of the current project. Omit for a tool-less child. Scoped reads require explicit terminal approval.")) ||
                json_object_set_new(cwd,"minLength",json_integer(1)) ||
                json_object_set_new(cwd,"maxLength",json_integer(4095)))return false;
        } else json_object_del(props,"cwd");
        json_object_del(props,"model");
        json_object_del(props,"notify_when_done");
        if(json_object_set_new(json_object_get(props,"timeout"),"maximum",json_integer(TOOL_CHAT_AGENT_DEADLINE)))return false;
    } else json_object_del(props,"force");
    return !json_object_set_new(json_object_get(props,"wait"),"maximum",json_integer(TOOL_CHAT_AGENT_WAIT_LIMIT)) &&
        !json_object_set_new(fn,"description",json_string(spawn ?
            (workspace ? "With explicit terminal approval, start a child using this chat's pinned model. Optional cwd enables only approved workspace reads." :
                         "With explicit terminal approval, start a tool-less child using this chat's pinned model.") :
            (workspace ? "With explicit terminal approval, resume a stopped child from this chat, retaining at most its originally approved workspace scope." :
                         "With explicit terminal approval, resume a stopped tool-less child from this chat.")));
}

static void local_reset(void) {
    advanced=false;
    tool_shell_async(NULL,NULL,NULL);
    profile_host_close();
    tool_agents_close(); tool_media_close(); tool_workspace_close();
    free(tool_persona); tool_persona=NULL;
    free(tool_system); tool_system=NULL;
}
uint64_t term_local_close(void) {
    guardian_close();local_reset();
    json_decref(enabled); enabled=NULL;
    chat_memory_close();
    search_close();
    child_read=false; spawn_cap=workspace=0;
    free((void*)tool_provider); tool_provider=NULL;
    free((void*)tool_config); tool_config=NULL;
    free((void*)tool_base); tool_base=NULL;
    free((void*)tool_proxy); tool_proxy=NULL;
    return 0;
}
static bool mode_allows_tool(int mode,const char *name) {
    return mode==0 || (mode==2 && !strcmp(name,"read_file")) ||
        (mode==4 && (tool_workspace_reader(name) & tool_workspace_readers(tool_child_tools())));
}
static char *start(json_t *req,int mode,const char **err) {
    term_local_close();
    const char *names=local_text(req,"names"), *provider=local_text(req,"provider"), *path=tool_str(req,"config");
    const char *base=local_text(req,"base");
    const char *proxy=base && !strncmp(base,"chatgpt:/",9) ? tool_img_root() : "";
    json_t *opt_in=json_object_get(req,"child_read");
    if(!names || !provider || !path || !base || !*base || !proxy || (opt_in && !json_is_boolean(opt_in))) return NULL;
    json_t *cap=json_object_get(req,"spawn_cap");
    if(cap && (mode!=0 || !isatty(STDIN_FILENO) || !isatty(STDERR_FILENO) || json_is_true(opt_in) ||
        !json_is_integer(cap) || json_integer_value(cap)<1 || json_integer_value(cap)>TOOL_AGENT_SLOT_LIMIT ||
        strncmp(provider,"chatgpt:",8) || !provider[8] || strncmp(base,"chatgpt:/",9) || !*proxy)) {
        *err="Invalid chat delegation grant";
        return NULL;
    }
    json_t *grant=json_object_get(req,"workspace_readers");
    unsigned readers=tool_workspace_readers(local_text(req,"workspace_readers"));
    const char *pinned=mode==4 ? tool_child_base("") : NULL;
    if((grant && (!cap || !readers)) || (mode==4 &&
        (json_is_true(opt_in) || !tool_child_workspace_valid() || strcmp(names,tool_child_tools()) ||
         !pinned || strcmp(base,pinned) || strncmp(provider,"chatgpt:",8) || !provider[8]))) {
        *err="Invalid child workspace reader grant";
        return NULL;
    }
    unsigned memory_allowed=0, memory_added=0;
    if(!chat_memory_open(json_object_get(req,"memory"),mode,opt_in,&memory_allowed)){
        *err="Invalid memory tool grant";
        term_local_close();
        return NULL;
    }
    tool_provider=strdup(provider); tool_config=*path?realpath(path,NULL):strdup("");
    tool_base=strdup(base); tool_proxy=strdup(proxy);
    if(!tool_provider || !tool_config || !tool_base || !tool_proxy){
        *err="cannot resolve local tool configuration";
        term_local_close();
        return NULL;
    }
    if(mode==2 || mode==4)tool_config_child_protect_init();
    workspace=readers;
    spawn_cap=cap ? (unsigned)json_integer_value(cap) : 0;
    json_t *catalog=json_loads(tool_catalog_json,JSON_REJECT_DUPLICATES,NULL);
    json_t *profile=json_object_get(req,"profile_tools");
    enabled=json_object();
    json_t *defs=json_array();
    char *copy=strdup(names), *save=NULL, *result=NULL;
    if(!copy || !enabled || !defs || !json_is_array(catalog)) goto done;
    if(profile && json_is_true(opt_in)){*err="Invalid installed profile tool grant";goto done;}
    if(!profile_host_open(profile,catalog,mode,err))goto done;
    bool web_opened=false;
    for(char *n=strtok_r(copy,",",&save);n;n=strtok_r(NULL,",",&save)) {
        if(!mode_allows_tool(mode,n)){*err="Tool is not enabled in child mode";goto done;}
        if((!strcmp(n,"web_search") || !strcmp(n,"read_url")) && !web_opened) {
            web_opened=search_open(tool_config);
            if(!web_opened){*err="Invalid search configuration";goto done;}
        }
        if(mode==4) {
            json_t *entry=workspace_tool_definition(n);
            json_t *schema=json_object_get(json_object_get(entry,"function"),"parameters");
            bool ok=entry && schema && !json_object_set(enabled,n,schema) && !json_array_append(defs,entry);
            json_decref(entry);
            if(!ok){*err="missing child workspace reader schema";goto done;}
            continue;
        }
        unsigned memory_bit=chat_memory_tool(n);
        if(memory_bit){
            if(!(memory_allowed & memory_bit) || (memory_added & memory_bit) || !chat_memory_add(memory_bit,defs,enabled)){
                *err="Invalid memory tool grant";goto done;
            }
            memory_added |= memory_bit;
            continue;
        }
        if(profile_host_has(n)) {
            if(!profile_host_add(n,defs,enabled)){*err="Invalid installed profile tool roster";goto done;}
            continue;
        }
        if((profile || memory_allowed || spawn_cap) && !chat_workspace_tool_name(n) && !(spawn_cap && foreground_agent_tool(n))){
            *err="Invalid chat tool grant";goto done;
        }
        size_t i; json_t *entry;
        json_array_foreach(catalog,i,entry) {
            json_t *fn=json_object_get(entry,"function"); const char *name=tool_str(fn,"name");
            if(!name || strcmp(name,n)) continue;
            json_t *schema=json_object_get(fn,"parameters");
            if(spawn_cap && !foreground_agent_schema(n,fn,schema))goto done;
            if(json_object_set(enabled,n,schema) || json_array_append(defs,entry))goto done;
            break;
        }
        if(!json_object_get(enabled,n)){*err="missing local tool schema";goto done;}
    }
    if(memory_added!=memory_allowed){*err="Invalid memory tool grant";goto done;}
    if(!profile_host_all_added()){*err="Invalid installed profile tool roster";goto done;}
    if(spawn_cap && !json_object_get(enabled,"spawn_agent")){*err="Invalid chat delegation grant";goto done;}
    for(unsigned bit=1;bit<=4;bit<<=1) {
        if((workspace & bit) && !json_object_get(enabled,tool_workspace_csv(bit))) {
            *err="Child workspace readers exceed the parent tool grant";goto done;
        }
    }
    result=json_dumps(defs,JSON_COMPACT);
    child_read=result && mode==0 && json_is_true(opt_in) &&
        json_object_get(enabled,"spawn_agent") && json_object_get(enabled,"read_file");
 done:
    free(copy); json_decref(catalog); json_decref(defs);
    if(!result) term_local_close();
    return result;
}

// Called only after an explicit TUI opt-in. Keep search separate from host
// startup: opening the host here would discard workspace and approval state.
// A provider that takes over mid-run keeps the search the launch already granted,
// so only that caller (granted) works without a terminal.
static char *enable_web(json_t *req, bool granted, const char **err) {
    const char *names = local_text(req,"names");
    bool search = names && (!strcmp(names,"web_search") || !strcmp(names,"web_search,read_url"));
    bool fetch = names && (!strcmp(names,"read_url") || !strcmp(names,"web_search,read_url"));
    if ((!search && !fetch) || !enabled || !tool_config || spawn_cap || chat_memory_root ||
        (!granted && (!isatty(STDIN_FILENO) || !isatty(STDERR_FILENO))) || json_object_size(req)!=1) {
        *err="Web tools are unavailable in this chat's local tool scope";
        return NULL;
    }
    json_t *catalog=json_loads(tool_catalog_json,JSON_REJECT_DUPLICATES,NULL);
    json_t *roster=json_array(), *updated=json_copy(enabled);
    char *result=NULL;
    if (!catalog || !roster || !updated) goto done;
    size_t i; json_t *entry;
    json_array_foreach(catalog,i,entry) {
        json_t *fn=json_object_get(entry,"function");
        const char *name=tool_str(fn,"name");
        if (!name || !((search && !strcmp(name,"web_search")) || (fetch && !strcmp(name,"read_url")))) continue;
        if (json_object_set(updated,name,json_object_get(fn,"parameters")) || json_array_append(roster,entry)) goto done;
    }
    if (json_array_size(roster)!=(size_t)(search+fetch)) goto done;
    result=json_dumps(roster,JSON_COMPACT);
    if (!result) goto done;
    if (!search_open(tool_config)) {
        *err="Invalid search configuration";
        free(result); result=NULL;
        goto done;
    }
    json_decref(enabled); enabled=updated; updated=NULL;
 done:
    json_decref(catalog); json_decref(roster); json_decref(updated);
    return result;
}

// The authority to call a tool comes from the CLI, never a model-provided
// field. The separate confirmed operation is issued only by the terminal UI.
struct binding { const char *name; ToolHandler fn; bool confirm; };
#define B(name,ask) {#name,tool_##name,ask}
static const struct binding registry[]={
    B(read_file,false),B(write_file,true),B(edit_file,true),B(unified_diff,true),
    B(glob,false),B(grep,false),B(shell,true),B(ask_user,false),
    B(view_image,false),B(show_media,false),B(inspect_media,false),B(image_generate,true),
    B(manage_workspace,true),B(initiate_handover,true),B(run_agent_script,true),
    B(web_search,false),B(read_url,false),
    {"spawn_agent",NULL,true},{"queue_agent",NULL,true},{"continue_agent",NULL,true},
    {"list_agents",NULL,false},{"wait_agent",NULL,false},{"cancel_agent",NULL,false},
    {"wait_for_jobs",NULL,false}
};
static bool child_workspace_pending(const char *name,json_t *args)
{
    bool writing = !strcmp(name,"write_file") || !strcmp(name,"edit_file");
    bool recursive = !strcmp(name,"glob") || !strcmp(name,"grep");
    if (!writing && !recursive && strcmp(name,"read_file") && strcmp(name,"view_image")) return false;
    const char *path = tool_str(args,!strcmp(name,"view_image") ? "file_path" : "path");
    return (path || recursive) && tool_workspace_child_pending(path && *path ? path : ".",writing);
}

static char *invoke_checked(const char *op,json_t *req,int mode,const char **err,bool reviewed) {
    json_t *identity=json_object_get(req,"name"), *args=json_object_get(req,"arguments");
    if(tool_validate_name(identity,err))return NULL;
    const char *name=json_string_value(identity);
    json_t *schema=mode_allows_tool(mode,name)?json_object_get(enabled,name):NULL;
    if(!schema){*err="Tool is not enabled";return NULL;}
    if(cm_local_stop()){*err="Code Mode tool scope expired";return NULL;}
    if(profile_host_has(name))return profile_host_call(op,name,args,mode,reviewed,err);
    profile_host_forget();
    if(chat_memory_tool(name))return chat_memory_invoke(op,name,schema,args,mode,reviewed,err);
    for(size_t i=0;i<sizeof registry/sizeof registry[0];i++) {
        const struct binding *b=registry+i;
        if(strcmp(b->name,name)) continue;
        if(tool_validate(schema,args,err))return NULL;
        bool ordinary_launch=agent_launch(name);
        // Refuse a disallowed agent before asking anyone to approve it.
        if((!strcmp(name,"spawn_agent") || !strcmp(name,"queue_agent")) && !tool_agent_permitted(args,err))return NULL;
        if(spawn_cap && ordinary_launch && (reviewed || !isatty(STDIN_FILENO) || !isatty(STDERR_FILENO))){
            *err="Delegated agent denied: interactive approval required";return NULL;
        }
        if(!strcmp(op,"agent_name") || !strcmp(op,"agent_scope")) {
            if(!spawn_cap || mode!=0 || !ordinary_launch){*err="No delegated agent launch";return NULL;}
            return !strcmp(op,"agent_name") ? tool_agent_name(name,args,spawn_cap,workspace,err) :
                                              tool_agent_scope(name,args,spawn_cap,workspace,err);
        }
        if(!strcmp(op,"agent_note")) {
            if(mode!=0 || !ordinary_launch){*err="No child scope note for this tool";return NULL;}
            // The manager takes its lock to inspect a retained continuation scope.
            unsigned readers=tool_workspace_readers(local_text(req,"workspace_readers"));
            if(json_object_get(req,"workspace_readers") && (!workspace || !readers)) {
                tool_agent_forget();
                *err="Invalid approved child workspace readers";
                return NULL;
            }
            return tool_agent_note(name,args,child_read,spawn_cap,workspace,readers,err);
        }
        bool workspace_pending = mode == 0 && tool_child_approval_available() && child_workspace_pending(name,args);
        bool confirm=b->confirm || workspace_pending;
        if(!strcmp(name,"manage_workspace")) {
            const char *action=tool_str(args,"action");
            // Listing grants and revoking access do not add any authority.
            if(action && (!strcmp(action,"list") || !strcmp(action,"revoke")))confirm=false;
        }
        if(!strcmp(op,"check"))return strdup(confirm?"confirm":"ready");
        // Issued by the CLI/web host only, after shell allow list, write-dir, or browser approval.
        bool write_preapproved = !strcmp(op, "preapproved") &&
            (!strcmp(name, "write_file") || !strcmp(name, "edit_file")) &&
            tool_workspace_write_grant_dir(tool_str(args, "path")) != NULL;
        bool preapproved = (!strcmp(op, "preapproved") && !strcmp(name, "shell")) ||
            write_preapproved || (!strcmp(op, "web_confirmed") && !mode && !ordinary_launch);
        // The managed-child operation consumes a one-shot decision for this
        // exact call. It never substitutes for a dedicated delegation grant.
        bool delegated_confirm = !strcmp(op,"child_confirmed") && confirm && !ordinary_launch &&
            mode == 0 && tool_child_take_approval(req);
        if(confirm && !reviewed && !preapproved && !delegated_confirm &&
           (strcmp(op,"confirmed") || !isatty(0) || !isatty(2))){*err="Tool denied: interactive approval required";return NULL;}
        if(strcmp(op,"confirmed") && strcmp(op,"call") && !preapproved && !delegated_confirm)return NULL;
        // An approval flow can outlive the cell. Do not start the operation
        // after its scoped deadline, even when approval has since arrived.
        if(cm_local_stop()){*err="Code Mode tool scope expired";return NULL;}
        if(!b->fn)return tool_agents(name,args,ordinary_launch && child_read,spawn_cap,workspace,err);
        char *result=NULL;
        if(mode==4) {
            if(tool_child_workspace_valid())result=workspace_tool(4,name,args,err);
            else *err="Child workspace no longer identifies the approved directory";
        } else {
            bool attach = b->fn == tool_view_image || b->fn == tool_inspect_media;
            if(attach) tool_media_begin(local_text(req,"call_id"));
            if (delegated_confirm && workspace_pending) tool_workspace_child_exact(true);
            result=b->fn(args,err);
            if (delegated_confirm && workspace_pending) tool_workspace_child_exact(false);
            if(attach && !tool_media_end(result != NULL,err)) {
                free(result);
                result=NULL;
            }
        }
        if(mode==2 || mode==4)tool_child_progress(result?'R':'E');
        return result;
    }
    *err="unknown local tool";return NULL;
}
// Code Mode exposes only these concrete builtin bindings, in discovery order.
// Descriptions and validation schemas still come from the native registry.
static const struct { const char *name; uint32_t bit; ToolHandler fn; } cm_read_tools[]={
    {"glob",CM_READ_GLOB,tool_glob}, {"grep",CM_READ_GREP,tool_grep},
    {"read_file",CM_READ_FILE,tool_read_file}
};
static json_t *cm_read_schema(uint32_t mask,const char *name) {
    for(size_t j=0;j<sizeof cm_read_tools/sizeof cm_read_tools[0];j++) {
        if(!(mask & cm_read_tools[j].bit) || strcmp(name,cm_read_tools[j].name))continue;
        json_t *schema=json_object_get(enabled,name);
        if(!json_is_object(schema))return NULL;
        for(size_t i=0;i<sizeof registry/sizeof registry[0];i++) {
            const struct binding *b=registry+i;
            if(!strcmp(b->name,name))return b->fn==cm_read_tools[j].fn && !b->confirm ? schema : NULL;
        }
    }
    return NULL;
}
json_t *cm_lt_describe(uint32_t mask) {
    json_t *roster=json_array();
    if(!roster || !enabled || !(mask & CM_READ_MASK) || tool_child_mode()!=0)return roster;
    json_t *catalog=json_loads(tool_catalog_json,JSON_REJECT_DUPLICATES,NULL);
    if(!json_is_array(catalog))goto fail;
    for(size_t j=0;j<sizeof cm_read_tools/sizeof cm_read_tools[0];j++) {
        const char *name=cm_read_tools[j].name;
        json_t *schema=cm_read_schema(mask,name);
        if(!schema)continue;
        const char *description=NULL;
        size_t i; json_t *entry;
        json_array_foreach(catalog,i,entry) {
            json_t *fn=json_object_get(entry,"function");
            const char *candidate=tool_str(fn,"name");
            if(candidate && !strcmp(candidate,name)){description=tool_str(fn,"description");break;}
        }
        if(!description)goto fail;
        json_t *copy=json_deep_copy(schema);
        if(!copy)goto fail;
        json_t *definition=json_pack("{s:s,s:s,s:O}","name",name,"description",description,"inputSchema",copy);
        json_decref(copy);
        if(!definition || json_array_append_new(roster,definition))goto fail;
    }
    json_decref(catalog);
    return roster;
 fail:
    json_decref(catalog);
    json_decref(roster);
    return NULL;
}
char *cm_lt_invoke(uint32_t mask,const char *name,json_t *args,const char **err) {
    int mode=tool_child_mode();
    json_t *schema=mode==0 && name ? cm_read_schema(mask,name) : NULL;
    if(!schema){*err="unknown_tool";return NULL;}
    // Distinguish malformed arguments from handler errors on the broker wire.
    // invoke still validates and authorizes every call along the native path.
    if(tool_validate(schema,args,NULL)){*err="invalid_arguments";return NULL;}
    json_t *req=json_pack("{s:s,s:O}","name",name,"arguments",args);
    if(!req){*err="tool_unavailable";return NULL;}
    char *text=invoke_checked("call",req,mode,err,false);
    json_decref(req);
    return text;
}
// Narrows an opened parent host to what an agent profile declares. Returns the
// read directories that could not be granted, one per line.
static char *agent_limits(const char *op,json_t *req,int mode,const char **err) {
    if(mode || !enabled)return NULL;
    if(!strcmp(op,"agent_spawn")) {
        json_t *names=json_object_get(req,"agents");
        json_int_t parallel=json_integer_value(json_object_get(req,"parallel"));
        if(parallel<0 || parallel>TOOL_AGENT_SLOT_LIMIT)parallel=0;
        return tool_agents_limit(names,(unsigned)parallel)?strdup("ok"):NULL;
    }
    if(json_is_true(json_object_get(req,"hide_cwd")))tool_workspace_hide_cwd();
    json_t *failed=json_array();
    size_t i;json_t *dir;
    json_array_foreach(json_object_get(req,"dirs"),i,dir) {
        const char *why=NULL,*path=json_string_value(dir);
        if(!path || !failed || (!tool_workspace_read_grant(path,json_is_true(json_object_get(req,"write")),&why) && json_array_append(failed,dir))) {
            json_decref(failed);return NULL;
        }
    }
    char *out=failed?json_dumps(failed,JSON_COMPACT):NULL;
    json_decref(failed);
    if(!out)*err="cannot apply agent read directories";
    return out;
}
static char *internal_request(const char *op,json_t *req,int mode,const char **err) {
    if (!strcmp(op, "chat_workspace_bind")) {
        const char *path = local_text(req, "path");
        if (mode || !path || json_object_size(req) != 1) return NULL;
        return tool_workspace_chat_bind(path, err) ? strdup("ok") : NULL;
    }
    // Set by the terminal adapter, not a provider-facing tool or argument.
    if(!strcmp(op,"terminal_watch")) {
        json_t *field=json_object_get(req,"fd");
        json_int_t fd=json_integer_value(field);
        if(mode || json_object_size(req)!=1 || !json_is_integer(field) || fd < -1 || fd > INT_MAX)return NULL;
        tool_exec_watch_terminal((int)fd);
        return strdup("ok");
    }
    if(!mode && (!strcmp(op,"shell_arm") || !strcmp(op,"shell_poll")))return tool_shell_async(op,req,err);
    // A launched worker may narrow its new registry. No tool callback may
    // issue this internal operation or turn an unconfirmed cwd into a grant.
    if(!strcmp(op,"child_unconfirmed_workspace")) {
        if(mode || !enabled || json_object_size(req))return NULL;
        tool_workspace_require_confirmation();
        return strdup("ok");
    }
    if(!strcmp(op,"take_file_diff")) {
        if(mode || json_object_size(req))return NULL;
        char *diff=tool_file_diff_take();
        return diff?diff:strdup("");
    }
    if(!strcmp(op,"agent_reads") || !strcmp(op,"agent_spawn"))return agent_limits(op,req,mode,err);
    if (!strcmp(op, "write_grant")) {
        if (mode != 0) return NULL;
        const char *path = local_text(req, "path");
        if (!path || json_object_size(req) != 1) return NULL;
        const char *dir = tool_workspace_write_grant_dir(path);
        return strdup(dir ? dir : "");
    }
    if (!strcmp(op, "wire_state")) {
        if (json_object_size(req)) return NULL;
        json_t *images = tool_media_snapshot();
        if (!json_object_size(images) && (!tool_system || !*tool_system)) return strdup("{}");
        json_t *out = json_pack("{s:O,s:s}", "images", images ? images : json_null(),
                                "system", tool_system ? tool_system : "");
        char *text = out ? json_dumps(out, JSON_COMPACT) : NULL;
        json_decref(out);
        return text;
    }
    if(!strcmp(op,"profile_forget")) {
        if(mode || json_object_size(req))return NULL;
        profile_host_forget();
        return strdup("ok");
    }
    if(mode==0 && !strncmp(op,"guard_",6)) {
        if(!strcmp(op,"guard_take")) {
            json_t *call=guardian_take(req,err);
            if (!call) return NULL;
            char *result=invoke_checked("confirmed",call,mode,err,true);
            json_decref(call);
            if (!result) *err="Allowed tool failed: check the result before retrying";
            return result;
        }
        if(!strcmp(op,"guard_yolo")) {
            const char *name=tool_str(req,"name");
            if(!guardian_unattended(name) || profile_host_has(name)){*err="Tool denied: interactive approval required";return NULL;}
            return invoke_checked("confirmed",req,mode,err,true);
        }
        if(!strcmp(op,"guard_start")) {
            json_t *call=json_object_get(req,"call");
            const char *name=tool_str(call,"name");
            if(chat_memory_tool(name)){*err="Guardian does not review memory tools";return NULL;}
            if(profile_host_has(name)){*err="Guardian does not review installed profile tools";return NULL;}
            if(spawn_cap && agent_launch(name)){*err="Guardian does not review delegated agent launches";return NULL;}
            char *check=invoke_checked("check",call,mode,err,false);
            bool ok=check && !strcmp(check,"confirm");free(check);
            if(!ok)return NULL;
        }
        return guardian_control(op,req,err);
    }
    if(!strcmp(op,"child_mode")) {
        if(json_object_size(req))return NULL;
        if((mode==2 || mode==4) && !tool_child_workspace_valid()){
            *err="Invalid child launch root";
            return NULL;
        }
        return strdup(mode==0?"parent":mode==1?"none":mode==2?"read":mode==4?"workspace":"delegated");
    }
    if(!strcmp(op,"child_tools")) {
        if(mode!=4 || json_object_size(req) || !tool_child_workspace_valid())return NULL;
        return strdup(tool_child_tools());
    }
    if(!strcmp(op,"child_base")) {
        const char *base=local_text(req,"base");
        if(mode==0 || json_object_size(req)!=1 || !base)return NULL;
        const char *pinned=tool_child_base(base);
        if(!pinned){*err="Local child transport changed";return NULL;}
        return strdup(pinned);
    }
    if(!strcmp(op,"child_ready")) {
        if(mode==0 || json_object_size(req))return NULL;
        if(mode==4 && (!json_is_object(enabled) || !json_object_size(enabled))) {
            *err="Child workspace readers were not opened";
            return NULL;
        }
        bool readable=mode==4 || (mode==2 && json_object_get(enabled,"read_file"));
        char *result=strdup("ok");
        if(result && !tool_child_ready(readable)){
            free(result);
            *err="Cannot confirm local child startup";
            return NULL;
        }
        return result;
    }
    // Worker operations are private dispatcher verbs, never model-controlled tool
    // names. The advanced argument schemas are checked by the manager rather
    // than weakening the registered legacy schemas (including model denial).
    if(!strncmp(op,"background_",11)) {
        if(mode || !spawn_cap) return NULL;
        if(!strcmp(op,"background_enable") && !json_object_size(req) && isatty(0) && isatty(1) && isatty(2)) {
            advanced=true;
            return strdup("ok");
        }
        if(!strcmp(op,"background_reset") && !json_object_size(req)) {
            advanced=false;
            background_agent_reset();
            return strdup("ok");
        }
        const char *name=local_text(req,"name");
        json_t *args=json_object_get(req,"arguments");
        if(!advanced || !name || !foreground_agent_tool(name) || !json_object_get(enabled,name) ||
           !json_is_object(args) || !isatty(0) || !isatty(2)) return NULL;
        bool control=!strcmp(op,"background_call") || !strcmp(op,"background_collect");
        if(agent_launch(name)==control) return NULL;
        unsigned readers=tool_workspace_readers(local_text(req,"workspace_readers"));
        if(json_object_get(req,"workspace_readers") &&
           (strcmp(op,"background_note") || !readers || (readers & ~workspace))) return NULL;
        return background_agent_tool(op+11,name,args,spawn_cap,workspace,readers,err);
    }
    if(!strcmp(op,"agent_idle")) {
        if(mode!=0 || !spawn_cap || json_object_size(req))return NULL;
        return strdup(tool_agents_idle()?"idle":"busy");
    }
    if(!strcmp(op,"agent_forget")) {
        if(mode!=0 || json_object_size(req))return NULL;
        tool_agent_forget();
        return strdup("ok");
    }
    if(!strcmp(op,"legacy_agent")) {
        if(mode==0){*err="Legacy child profiles require child mode";return NULL;}
        const char *name=tool_str(req,"name");
        if(json_object_size(req)!=1 || !name || strlen(name)!=json_string_length(json_object_get(req,"name")))return NULL;
        return tool_profile(name,err);
    }
    if(mode==0 && !strcmp(op,"web_enable")) return enable_web(req,false,err);
    if(mode==0 && !strcmp(op,"web_switch")) {
        const char *names=local_text(req,"names");
        if (!names || json_object_size(req)!=1) return NULL;
        json_object_del(enabled,"web_search");
        json_object_del(enabled,"read_url");
        if (*names) return enable_web(req,true,err);
        search_close();
        return strdup("[]");
    }
    if(mode==0 && !strcmp(op,"web_disable")) {
        if (json_object_size(req) || !isatty(STDIN_FILENO) || !isatty(STDERR_FILENO)) return NULL;
        if (enabled) {
            json_object_del(enabled,"web_search");
            json_object_del(enabled,"read_url");
        }
        search_close();
        return strdup("ok");
    }
    if(mode==0 && !strcmp(op,"web_options")) {
        const char *path=local_text(req,"config"), *provider=local_text(req,"provider");
        if(path && provider) return search_options(path,provider,err);
        return NULL;
    }
    if(!strcmp(op,"open"))return start(req,mode,err);
    if(!strcmp(op,"turn")) {
        const char *route=local_text(req,"provider");
        const char *colon=route?strchr(route,':'):NULL;
        const char *old=tool_provider?strchr(tool_provider,':'):NULL;
        if(mode!=0 || json_object_size(req)!=1 || !colon || !old || !colon[1] ||
           colon-route!=old-tool_provider || strncmp(route,tool_provider,colon-route))return NULL;
        if(spawn_cap && strcmp(route,tool_provider)){*err="Delegated chat model is pinned";return NULL;}
        char *selected=strdup(route);
        if(!selected)return NULL;
        free((void*)tool_provider); tool_provider=selected;
        tool_media_close();
        return strdup("ok");
    }
    return invoke_checked(op,req,mode,err,false);
}
uint64_t term_local(const uint8_t *operation,size_t olen,const uint8_t *payload,size_t plen,uint8_t *out,size_t cap) {
    char op[32];
    if(!cap || olen>=sizeof op || memchr(operation,0,olen) || plen>16*1024*1024)return 0;
    memcpy(op,operation,olen);op[olen]=0;
    if(strcmp(op,"take_file_diff"))free(tool_file_diff_take());
    char *result=NULL; const char *err=NULL;
    int mode=tool_child_mode();
    if(mode<0) { err="Invalid child launch context"; }
    else if(!strcmp(op,"clear")){ local_reset(); result=strdup("ok"); }
    else {
        int cfd=!strncmp(op,"call_fd:",8)?atoi(op+8):-1;
        if(cfd>=0){ mp_cancel_fd=cfd; strcpy(op,"call"); }
        json_t *req=json_loadb((const char*)payload,plen,JSON_REJECT_DUPLICATES,NULL);
        if(json_is_object(req))result=internal_request(op,req,mode,&err);
        if(cfd>=0)mp_cancel_fd=-1;
        json_decref(req);
    }
    const char *text=result?result:(err?err:"invalid local tool request");
    size_t len=strlen(text);out[0]=result?'+':'-';
    if(len<cap)memcpy(out+1,text,len);
    free(result);return len<cap?len+1:0;
}
