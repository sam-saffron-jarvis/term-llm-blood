/* Fixed, chat-local bindings. Neither YAML nor a model call defines a command
 * or a provider schema. The CLI supplies this metadata only after opt-in. */
#include "internal/tools/chat_memory_runner.inc"

static char *chat_memory_root, *chat_memory_key;
static const struct {
    const char *name, *description, *parameters;
} chat_memory_tools[] = {
    {"memory_recall", "Search this agent's memory; each call requires terminal approval.",
     "{\"type\":\"object\",\"properties\":{"
     "\"queries\":{\"type\":\"array\",\"minItems\":1,\"maxItems\":4,"
         "\"items\":{\"type\":\"string\",\"minLength\":2}},"
     "\"mode\":{\"type\":\"string\",\"enum\":[\"focus\",\"broad\"]},"
     "\"path_prefix\":{\"type\":\"string\"},"
     "\"max_chars\":{\"type\":\"integer\",\"minimum\":2000,\"maximum\":40000}},"
     "\"required\":[\"queries\"],\"additionalProperties\":false}"},
    {"memory_inspect", "Inspect one memory fragment; each call requires terminal approval.",
     "{\"type\":\"object\",\"properties\":{\"path\":{\"type\":\"string\","
     "\"description\":\"Fragment path: fragments/<category>/<name>.md\"}},"
     "\"required\":[\"path\"],\"additionalProperties\":false}"},
};

static unsigned chat_memory_tool(const char *name) {
    if (name) {
        for (size_t i=0;i<sizeof chat_memory_tools/sizeof chat_memory_tools[0];i++)
            if (!strcmp(name,chat_memory_tools[i].name)) return 1u << i;
    }
    return 0;
}

static bool chat_workspace_tool_name(const char *name) {
    return !strcmp(name,"read_file") || !strcmp(name,"glob") || !strcmp(name,"grep") ||
           !strcmp(name,"edit_file") || !strcmp(name,"write_file") || !strcmp(name,"shell");
}

static void chat_memory_close(void) {
    free(chat_memory_root); chat_memory_root=NULL;
    free(chat_memory_key); chat_memory_key=NULL;
}

static bool chat_memory_open(json_t *memory,int mode,json_t *child_opt_in,unsigned *mask) {
    if (!memory) return true;
    if (mode!=0 || !isatty(STDIN_FILENO) || !isatty(STDERR_FILENO) || json_is_true(child_opt_in) ||
        !json_is_object(memory) || json_object_size(memory)!=3) return false;
    const char *root=local_text(memory,"root"), *key=local_text(memory,"key");
    if (!root || root[0]!='/' || !key || !*key || strlen(key)>255 ||
        !strcmp(key,".") || !strcmp(key,"..") || strpbrk(key,"/\\")) return false;
    json_t *allowed=json_object_get(memory,"names"), *entry;
    if (!json_is_array(allowed) || !json_array_size(allowed) || json_array_size(allowed)>2) return false;
    size_t i;
    json_array_foreach(allowed,i,entry) {
        const char *name=json_string_value(entry);
        if (!name || strlen(name)!=json_string_length(entry)) return false;
        unsigned bit=chat_memory_tool(name);
        if (!bit || (*mask & bit)) return false;
        *mask |= bit;
    }
    chat_memory_root=strdup(root);
    chat_memory_key=strdup(key);
    return chat_memory_root && chat_memory_key;
}

static bool chat_memory_add(unsigned bit,json_t *roster,json_t *schemas) {
    for (size_t i=0;i<sizeof chat_memory_tools/sizeof chat_memory_tools[0];i++) {
        if (bit!=(1u << i)) continue;
        json_t *schema=json_loads(chat_memory_tools[i].parameters,JSON_REJECT_DUPLICATES,NULL);
        if (!schema) return false;
        json_t *def=json_pack("{s:s,s:{s:s,s:s,s:O}}", "type","function","function",
            "name",chat_memory_tools[i].name,"description",chat_memory_tools[i].description,"parameters",schema);
        bool ok=def && !json_object_set(schemas,chat_memory_tools[i].name,schema) && !json_array_append(roster,def);
        json_decref(def);
        json_decref(schema);
        return ok;
    }
    return false;
}

// The first component is the category. Project fragments commonly have
// several subdirectories. Validate each component before showing a prompt.
static bool chat_memory_fragment(const char *path) {
    if (!path || strncmp(path,"fragments/",10) || strlen(path)>240 || strstr(path,"..")) return false;
    const char *p=path+10, *end=p+strlen(p);
    if (end-p<=3 || strcmp(end-3,".md")) return false;
    bool category=true, first=true;
    for (;p<end-3;p++) {
        char c=*p;
        if ((c>='a' && c<='z') || (c>='0' && c<='9')) { first=false; continue; }
        if (first) return false;
        if (c=='/') { category=false; first=true; continue; }
        if (c!='-' && c!='_' && (c!='.' || category)) return false;
    }
    return !category && !first;
}

static char *chat_memory_invoke(const char *op,const char *name,json_t *schema,json_t *args,
                        int mode,bool reviewed,const char **err) {
    if (mode!=0 || !chat_memory_root || !chat_memory_key || reviewed || !isatty(STDIN_FILENO) || !isatty(STDERR_FILENO) ||
        (strcmp(op,"check") && strcmp(op,"confirmed"))) {
        *err="Memory tool denied: interactive approval required";
        return NULL;
    }
    // tool_validate treats null optional builtin arguments as omitted. Memory
    // scripts accept the stricter fixed schema; check before displaying it.
    if (tool_validate(schema,args,NULL) || json_is_null(json_object_get(args,"mode")) ||
        json_is_null(json_object_get(args,"path_prefix")) || json_is_null(json_object_get(args,"max_chars")) ||
        (!strcmp(name,"memory_inspect") && !chat_memory_fragment(tool_str(args,"path")))) {
        *err="Invalid memory tool arguments";
        return NULL;
    }
    if (!strcmp(op,"check")) return strdup("confirm");
    return chat_memory_runner_call(chat_memory_root,chat_memory_key,name,args,err);
}
