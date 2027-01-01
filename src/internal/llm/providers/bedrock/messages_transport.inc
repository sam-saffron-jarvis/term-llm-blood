// The scoped caller is bound by discovery, not by the model ID. Keep the
// Messages operation fixed across completed tool batches. The ID is not
// duplicated inside a Bedrock invocation, so check its exact escaped segment.
uint64_t term_bedrock_messages_submit(const uint8_t *mount,size_t ml,const uint8_t *id,size_t n,
                         const uint8_t *wire,size_t len,const uint8_t *suffix,size_t sl) {
    if (!bedrock_responses_bind_mount(mount,ml,0) || !len || len>GPT_LIMIT || memchr(wire,0,len) ||
        !sl || sl>=sizeof pv.copilot.invoke || memchr(suffix,0,sl) ||
        !n || n!=strlen(pv.copilot.id) || memcmp(id,pv.copilot.id,n) ||
        !provider_allowed(pv.entry,pv.copilot.id) || !provider_allowed(pv.entry,pv.delegated.model)) return 0;
    if (ml) {
        char *escaped=curl_easy_escape(NULL,pv.copilot.id,(int)n);
        if (!escaped) return 0;
        int end=snprintf(pv.copilot.invoke,sizeof pv.copilot.invoke,
                         "/model/%s/invoke-with-response-stream",escaped);
        curl_free(escaped);
        if (end<1 || (size_t)end>=sizeof pv.copilot.invoke) return 0;
    }
    char url[3500];
    if (sl!=strlen(pv.copilot.invoke) || memcmp(suffix,pv.copilot.invoke,sl) ||
        !scoped_http_url(url,sizeof url,pv.copilot.mount,pv.copilot.invoke)) return 0;
    char *body=strndup((const char *)wire,len);
    if (!body) return 0;
    pv.copilot.stage=SCOPED_HTTP_POST;
    int ok=delegated_http(DELEGATED_STREAM,url,body);
    free(body);
    if (!ok) provider_cancel();
    return ok;
}
