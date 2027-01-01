#define _GNU_SOURCE
#include "internal/codemode/receipt.h"
#include <sys/random.h>
#include <string.h>

static const char cell_alphabet[] = "0123456789abcdefghjkmnpqrstvwxyz";
static uint8_t cell_reserved[1U << 17];

int cm_cell_id(char out[CM_CELL_ID_SIZE]) {
    for (unsigned attempt=0; attempt<8; ++attempt) {
        uint8_t raw[4];
        if (getentropy(raw,sizeof raw)) return -1;
        unsigned index=0;
        for (size_t i=0; i<sizeof raw; ++i) index=(index<<5)|(raw[i]&31U);
        uint8_t mask=1U<<(index&7U);
        if (cell_reserved[index>>3]&mask) continue;
        cell_reserved[index>>3]|=mask;
        out[0]='s';
        for (size_t i=0; i<sizeof raw; ++i) out[i+1]=cell_alphabet[raw[i]&31U];
        out[CM_CELL_ID_SIZE-1]=0;
        return 0;
    }
    return -1;
}

int cm_call_id(char out[CM_CALL_ID_SIZE]) {
    static const char alphabet[]="ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
    uint8_t raw[16];
    if (getentropy(raw,sizeof raw)) return -1;
    memcpy(out,"call_",5);
    size_t written=5;
    unsigned bits=0, value=0;
    for (size_t i=0; i<sizeof raw; ++i) {
        value=(value<<8)|raw[i];
        bits+=8;
        while (bits>=5) {
            bits-=5;
            out[written++]=alphabet[(value>>bits)&31U];
        }
    }
    out[written++]=alphabet[(value<<(5-bits))&31U];
    out[written]=0;
    return 0;
}

// Jansson has already checked UTF-8. Match formatutil's control/space rules
// without borrowing the machine's locale or storing unnormalized labels.
static uint32_t next_rune(const unsigned char *text, size_t *i) {
    unsigned c=text[(*i)++];
    if (c<0x80) return c;
    unsigned tail=c<0xe0?1:c<0xf0?2:3;
    c&=(1U<<(6-tail))-1U;
    for (unsigned j=0; j<tail; ++j) c=(c<<6)|(text[(*i)++]&63U);
    return c;
}

static bool rune_space(uint32_t c) {
    return c==' ' || (c>=9 && c<=13) || c==0x85 || c==0xa0 || c==0x1680 ||
        (c>=0x2000 && c<=0x200a) || c==0x2028 || c==0x2029 || c==0x202f ||
        c==0x205f || c==0x3000;
}

bool cm_id_valid(json_t *value) {
    const unsigned char *text=(const unsigned char *)json_string_value(value);
    size_t len=json_string_length(value);
    if (!text || len==0 || len>4096 || memchr(text,0,len)) return false;
    for (size_t i=0; i<len;) if (!rune_space(next_rune(text,&i))) return true;
    return false;
}

void cm_label(json_t *value, char out[CM_LABEL_SIZE]) {
    out[0]=0;
    const unsigned char *text=(const unsigned char *)json_string_value(value);
    size_t len=json_string_length(value), runes=0, written=0;
    bool gap=false;
    for (size_t i=0; i<len;) {
        size_t start=i;
        uint32_t c=next_rune(text,&i);
        if (c=='@' || c=='\r' || c=='\n' || c=='\v' || c=='\f' ||
            c==0x85 || c==0x2028 || c==0x2029) goto invalid;
        if (rune_space(c) || c<32 || (c>=0x7f && c<=0x9f)) {
            gap=written>0;
            continue;
        }
        runes+=gap?2:1;
        if (runes>76) goto invalid;
        if (gap) out[written++]=' ';
        memcpy(out+written,text+start,i-start);
        written+=i-start;
        gap=false;
    }
    out[written]=0;
    return;
invalid:
    out[0]=0;
}

// If a byte limit ends inside a code point, exclude that whole code point.
// Jansson validates the resulting prefix (including all uncut strings).
static size_t utf8_prefix(const char *s, size_t length, size_t limit) {
    if (length <= limit) return length;
    while (limit && ((unsigned char)s[limit] & 0xc0) == 0x80) --limit;
    return limit;
}

json_t *cm_receipt(const char *status, const char *id, const char *output,
                   const char *error, unsigned max_output_tokens) {
    if (!status || !*status) status = "failed";
    if (!output) output = "";
    if (!error) error = "";
    if (!max_output_tokens) max_output_tokens = CM_DEFAULT_OUTPUT_TOKENS;

    size_t length = strlen(output);
    size_t shown = length;
    // Compare before multiplying so even an unchecked token count cannot wrap.
    if (max_output_tokens <= length / 4)
        shown = utf8_prefix(output, length, (size_t)max_output_tokens * 4);

    json_t *receipt = json_object();
    if (!receipt) return NULL;

    if (json_object_set_new(receipt, "status", json_string(status)) ||
        json_object_set_new(receipt, "cell_id", json_string(id ? id : "")))
        goto fail;

    if (json_object_set_new(receipt, "output", json_stringn(output, shown))) {
        if (json_object_set_new(receipt, "output", json_string(""))) goto fail;
        shown = 0;
        if (!*error) error = "Error: cell output unavailable";
    }
    if (!*error && strcmp(status, "failed") == 0)
        error = "Error: cell failed";
    size_t error_len = utf8_prefix(error, strlen(error), 2048);
    if (json_object_set_new(receipt, "error", json_stringn(error, error_len)) &&
        json_object_set_new(receipt, "error", json_string("Error: cell diagnostic unavailable")))
        goto fail;

    if (error[error_len] && json_object_set_new(receipt, "error_truncated", json_true())) goto fail;
    if (!strcmp(status, "cancelled") && json_object_set_new(receipt, "error_code", json_string("cancelled"))) goto fail;
    // Observation budget clipping happens separately, while retaining the suffix.
    if (json_object_set_new(receipt, "output_limited", json_boolean(shown < length)))
        goto fail;
    return receipt;

fail:
    json_decref(receipt);
    return NULL;
}

json_t *cm_observe_receipt(json_t *source, size_t *offset, unsigned max_tokens,
                           unsigned max_wait, uint64_t elapsed_ms, const char *label) {
    json_t *output=json_object_get(source,"output");
    const char *text=json_string_value(output);
    size_t length=json_string_length(output);
    if (!text || *offset>length) return NULL;
    if (!max_tokens) max_tokens=CM_DEFAULT_OUTPUT_TOKENS;
    size_t remaining=length-*offset;
    size_t shown=utf8_prefix(text+*offset,remaining,(size_t)max_tokens*4);
    json_t *page=json_copy(source);
    if (!page) return NULL;
    if (json_object_set_new(page,"output",json_stringn(text+*offset,shown)) ||
        json_object_set_new(page,"output_limited",json_boolean(shown<remaining)) ||
        json_object_set_new(page,"has_more_output",json_boolean(shown<remaining)) ||
        json_object_set_new(page,"max_output_tokens",json_integer(max_tokens)) ||
        json_object_set_new(page,"max_wait",json_integer(max_wait)) ||
        json_object_set_new(page,"elapsed_ms",json_integer((json_int_t)elapsed_ms)) ||
        (label && *label && json_object_set_new(page,"label",json_string(label)))) {
        json_decref(page);
        return NULL;
    }
    *offset+=shown;
    return page;
}

#define AUDIT_COUNT (CM_MAX_BRIDGE_CALLS + 1)

int cm_audit_begin(struct cm_audit *audit, uint32_t seq, const char *name) {
    if (!seq || seq>AUDIT_COUNT || audit->rows[seq-1]) return -1;
    char id[CM_CALL_ID_SIZE];
    if (cm_call_id(id)) return -1;
    json_t *row=json_pack("{s:s,s:s,s:s,s:s}", "call_id",id,"name",name,
                           "status","executing","outcome","outcome_unknown");
    if (!row) return -1;
    audit->rows[seq-1]=row;
    audit->dirty[seq-1]=true;
    return 0;
}

void cm_audit_finish(struct cm_audit *audit, uint32_t seq,
                     const char *outcome, const char *error, bool is_error) {
    if (!seq || seq>AUDIT_COUNT || !audit->rows[seq-1]) return;
    json_t *row=json_copy(audit->rows[seq-1]);
    if (!row || json_object_set_new(row,"status",json_string(error?"failed":"completed")) ||
        json_object_set_new(row,"outcome",json_string(outcome)) ||
        (error && json_object_set_new(row,"error",json_string(error))) ||
        (is_error && json_object_set_new(row,"isError",json_true()))) {
        json_decref(row);
        return;
    }
    json_decref(audit->rows[seq-1]);
    audit->rows[seq-1]=row;
    audit->dirty[seq-1]=true;
}

void cm_audit_reply(struct cm_audit *audit, uint32_t seq, json_t *reply) {
    // Project only known codes, never arbitrary tool output or diagnostics.
    const char *error=json_string_value(json_object_get(reply,"error"));
    if (error) {
        const char *codes[]={"denied","permission_denied","unknown_tool","invalid_arguments",
                             "invalid_swarm","limit_exceeded"};
        for (size_t i=0; i<sizeof codes/sizeof *codes; ++i) {
            size_t n=strlen(codes[i]);
            if (!strncmp(error,codes[i],n) && (error[n]==0 || error[n]==':')) {
                cm_audit_finish(audit,seq,"not_dispatched",codes[i],false);
                return;
            }
        }
        if (!strcmp(error,"result_limit") || !strncmp(error,"result_limit:",13)) {
            cm_audit_finish(audit,seq,"completed","result_limit",false);
        } else if (!strcmp(error,"outcome_unknown") || !strncmp(error,"outcome_unknown:",16)) {
            cm_audit_finish(audit,seq,"outcome_unknown","outcome_unknown",false);
        } else {
            cm_audit_finish(audit,seq,"outcome_unknown","tool_error",false);
        }
    } else if (json_is_true(json_object_get(reply,"timedOut"))) {
        cm_audit_finish(audit,seq,"outcome_unknown","cancelled",false);
    } else {
        cm_audit_finish(audit,seq,"completed",NULL,json_is_true(json_object_get(reply,"isError")));
    }
}

bool cm_audit_page(struct cm_audit *audit, json_t *page, bool terminal) {
    json_t *calls=NULL,*unsettled=NULL;
    for (size_t i=0; i<AUDIT_COUNT; ++i) {
        json_t *row=audit->rows[i];
        if (!row) continue;
        if (audit->dirty[i]) {
            if (!calls) calls=json_array();
            if (!calls || json_array_append(calls,row)) goto fail;
        }
        const char *outcome=json_string_value(json_object_get(row,"outcome"));
        if (terminal && outcome && !strcmp(outcome,"outcome_unknown")) {
            if (!unsettled) unsettled=json_array();
            if (!unsettled || json_array_append(unsettled,row)) goto fail;
        }
    }
    if ((calls && json_object_set(page,"calls",calls)) ||
        (unsettled && json_object_set(page,"unsettled_calls",unsettled))) goto fail;
    memset(audit->dirty,0,sizeof audit->dirty);
    json_decref(calls);
    json_decref(unsettled);
    return true;
fail:
    json_decref(calls);
    json_decref(unsettled);
    return false;
}

void cm_audit_clear(struct cm_audit *audit) {
    for (size_t i=0; i<AUDIT_COUNT; ++i) json_decref(audit->rows[i]);
}
