#define _POSIX_C_SOURCE 200809L
#include "internal/llm/factory/provider.h"

#include <openssl/err.h>
#include <openssl/pem.h>
#include <openssl/x509v3.h>
#include <time.h>

#if OPENSSL_VERSION_NUMBER >= 0x40000000L
typedef const X509_EXTENSION CaExtension;
#else
typedef X509_EXTENSION CaExtension;
#endif

#if OPENSSL_VERSION_NUMBER < 0x40100000L
#define ASN1_STRING_get_length ASN1_STRING_length
#endif

static X509 *read_ca(const char *pem) {
    static const char begin[] = "-----BEGIN CERTIFICATE-----";
    static const char space[] = " \t\n\r\v\f";
    const size_t limit = 32 * 1024;
    size_t len = strnlen(pem, limit + 1);
    if (!len || len > limit)
        return NULL;
    pem += strspn(pem, space);
    // PEM_read_bio searches for objects; do not let it skip a malformed block.
    if (strncmp(pem, begin, sizeof begin - 1) || strstr(pem + sizeof begin - 1, "-----BEGIN"))
        return NULL;

    BIO *bio = BIO_new_mem_buf(pem, -1);
    if (!bio)
        return NULL;
    char *name = NULL, *header = NULL, *tail = NULL;
    unsigned char *der = NULL;
    long n = 0;
    X509 *cert = NULL;
    if (PEM_read_bio(bio, &name, &header, &der, &n) == 1 && !strcmp(name, "CERTIFICATE") && !*header &&
        n > 0) {
        long left = BIO_get_mem_data(bio, &tail);
        while (left > 0 && *tail && strchr(space, *tail)) {
            ++tail;
            --left;
        }
        if (left == 0) {
            const unsigned char *p = der;
            cert = d2i_X509(NULL, &p, n);
            if (p != der + n) {
                X509_free(cert);
                cert = NULL;
            }
        }
    }
    OPENSSL_free(name);
    OPENSSL_free(header);
    OPENSSL_free(der);
    BIO_free(bio);
    return cert;
}

// Decode the entire extension value, not just a valid prefix.
static void *read_extension(CaExtension *ext, const ASN1_ITEM *type) {
    if (!ext)
        return NULL;
    const ASN1_OCTET_STRING *der = X509_EXTENSION_get_data(ext);
    long n = (long)ASN1_STRING_get_length(der);
    if (n <= 0)
        return NULL;
    const unsigned char *start = ASN1_STRING_get0_data(der), *p = start;
    ASN1_VALUE *value = ASN1_item_d2i(NULL, &p, n, type);
    if (p == start + n)
        return value;
    ASN1_item_free(value, type);
    return NULL;
}

static CaExtension *extension(X509 *cert, int nid) {
    int index = X509_get_ext_by_NID(cert, nid, -1);
    return index < 0 ? NULL : X509_get_ext(cert, index);
}

static int integer_zero(const ASN1_INTEGER *value) {
    int64_t n;
    return value && ASN1_INTEGER_get_int64(&n, value) == 1 && n == 0;
}

static int ca_usage(X509 *cert) {
    BASIC_CONSTRAINTS *bc =
        read_extension(extension(cert, NID_basic_constraints), ASN1_ITEM_rptr(BASIC_CONSTRAINTS));
    int ok = bc && bc->ca && integer_zero(bc->pathlen);
    BASIC_CONSTRAINTS_free(bc);
    if (!ok)
        return 0;

    CaExtension *ext = extension(cert, NID_key_usage);
    if (ext) {
        ASN1_BIT_STRING *ku = read_extension(ext, ASN1_ITEM_rptr(ASN1_BIT_STRING));
        int used = 0;
        for (int i = 0; ku && i < 9; ++i)
            used |= ASN1_BIT_STRING_get_bit(ku, i);
        ok = ku && (!used || ASN1_BIT_STRING_get_bit(ku, 5)); // keyCertSign
        ASN1_BIT_STRING_free(ku);
        if (!ok)
            return 0;
    }

    EXTENDED_KEY_USAGE *eku =
        read_extension(extension(cert, NID_ext_key_usage), ASN1_ITEM_rptr(EXTENDED_KEY_USAGE));
    ok = eku && sk_ASN1_OBJECT_num(eku) == 1 &&
         OBJ_obj2nid(sk_ASN1_OBJECT_value(eku, 0)) == NID_server_auth;
    EXTENDED_KEY_USAGE_free(eku);
    return ok;
}

// An exclusion names the host's subdomains, with a leading dot.
static int host_bit(const ASN1_IA5STRING *dns, int excluded, const char *const *hosts, int count) {
    const char *name = (const char *)ASN1_STRING_get0_data(dns);
    size_t len = (size_t)ASN1_STRING_get_length(dns);
    if (excluded) {
        if (!len || *name != '.')
            return 0;
        ++name;
        --len;
    }
    for (int i = 0; i < count; ++i)
        if (strlen(hosts[i]) == len && !memcmp(name, hosts[i], len))
            return 1 << i;
    return 0;
}

static int subtree_set(const STACK_OF(GENERAL_SUBTREE) * subtrees, int excluded, const char *const *hosts,
                       int count) {
    static const unsigned char zero[16] = {0};
    static const unsigned char mapped_prefix[12] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 255, 255};
    int seen = 0;
    for (int i = 0; i < sk_GENERAL_SUBTREE_num(subtrees); ++i) {
        const GENERAL_SUBTREE *s = sk_GENERAL_SUBTREE_value(subtrees, i);
        if (!s || !s->base || (s->minimum && !integer_zero(s->minimum)) || s->maximum)
            return 0;
        int bit = 0;
        if (s->base->type == GEN_DNS) {
            bit = host_bit(s->base->d.dNSName, excluded, hosts, count);
        } else if (excluded && s->base->type == GEN_IPADD) {
            const ASN1_OCTET_STRING *ip = s->base->d.iPAddress;
            size_t n = (size_t)ASN1_STRING_get_length(ip);
            const unsigned char *bytes = ASN1_STRING_get0_data(ip);
            // A /0 mask excludes the entire family, regardless of address bits.
            if (n == 8 && !memcmp(bytes + 4, zero, 4))
                bit = 1 << count;
            if (n == 32 && memcmp(bytes, mapped_prefix, sizeof mapped_prefix) &&
                !memcmp(bytes + 16, zero, 16))
                bit = 2 << count;
        }
        if (!bit || (seen & bit))
            return 0;
        seen |= bit;
    }
    return seen == (1 << (excluded ? count + 2 : count)) - 1;
}

static int ca_scope(X509 *cert, const char *const *hosts, int count) {
    CaExtension *ext = extension(cert, NID_name_constraints);
    if (!ext || !X509_EXTENSION_get_critical(ext))
        return 0;
    NAME_CONSTRAINTS *nc = read_extension(ext, ASN1_ITEM_rptr(NAME_CONSTRAINTS));
    int ok = nc && subtree_set(nc->permittedSubtrees, 0, hosts, count) &&
             subtree_set(nc->excludedSubtrees, 1, hosts, count);
    NAME_CONSTRAINTS_free(nc);
    return ok;
}

static int ca_valid(X509 *cert, const char *const *hosts, int count) {
    if (X509_get_version(cert) != 2)
        return 0;
    for (int i = 0; i < X509_get_ext_count(cert); ++i) {
        CaExtension *ext = X509_get_ext(cert, i);
        if (X509_get_ext_by_OBJ(cert, X509_EXTENSION_get_object(ext), i) >= 0)
            return 0;
    }
    time_t now = time(NULL), horizon = now + 24 * 60 * 60;
    int not_before = ASN1_TIME_cmp_time_t(X509_get0_notBefore(cert), now);
    if (now == (time_t)-1 || (not_before != -1 && not_before != 0) ||
        ASN1_TIME_cmp_time_t(X509_get0_notAfter(cert), horizon) != 1 || !ca_usage(cert) ||
        !ca_scope(cert, hosts, count))
        return 0;

    EVP_PKEY *key = X509_get0_pubkey(cert); // borrowed public key only
    int digest = NID_undef;
    return key && !X509_NAME_cmp(X509_get_subject_name(cert), X509_get_issuer_name(cert)) &&
           X509_get_signature_info(cert, &digest, NULL, NULL, NULL) == 1 && digest != NID_md5 &&
           digest != NID_sha1 && digest != NID_md5_sha1 && X509_verify(cert, key) == 1;
}

// Validate one public native-proxy CA for exactly these hosts; never install a trust anchor or log errors.
int acp_trust(const char *pem, const char *const *hosts, int count) {
    if (!pem)
        return 0;
    int marked = ERR_set_mark();
    X509 *cert = read_ca(pem);
    int ok = cert && ca_valid(cert, hosts, count);
    X509_free(cert);
    if (marked)
        ERR_pop_to_mark();
    else
        ERR_clear_error();
    return ok;
}
