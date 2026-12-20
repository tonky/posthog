#define _GNU_SOURCE
#include <dlfcn.h>
#include <dirent.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

static const char *enact_tz_remap(const char *p, char *b, size_t cap) {
    const char *pfx = "/usr/share/zoneinfo";
    if (!p || strncmp(p, pfx, 19) != 0 || (p[19] != '\0' && p[19] != '/')) return p;
    const char *tz = getenv("TZDIR");
    if (!tz || !*tz) return p;
    int n = snprintf(b, cap, "%s%s", tz, p + 19);
    return (n > 0 && (size_t)n < cap) ? b : p;
}
int __xstat(int v, const char *p, struct stat *s) {
    static int (*fn)(int, const char *, struct stat *);
    if (!fn) fn = dlsym(RTLD_NEXT, "__xstat");
    char b[4096]; return fn(v, enact_tz_remap(p, b, sizeof b), s);
}
int __xstat64(int v, const char *p, struct stat64 *s) {
    static int (*fn)(int, const char *, struct stat64 *);
    if (!fn) fn = dlsym(RTLD_NEXT, "__xstat64");
    char b[4096]; return fn(v, enact_tz_remap(p, b, sizeof b), s);
}
int stat(const char *p, struct stat *s) {
    static int (*fn)(const char *, struct stat *);
    if (!fn) fn = dlsym(RTLD_NEXT, "stat");
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b), s);
}
int stat64(const char *p, struct stat64 *s) {
    static int (*fn)(const char *, struct stat64 *);
    if (!fn) fn = dlsym(RTLD_NEXT, "stat64");
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b), s);
}
int newfstatat(int fd, const char *p, struct stat *s, int f) {
    static int (*fn)(int, const char *, struct stat *, int);
    if (!fn) fn = dlsym(RTLD_NEXT, "newfstatat");
    char b[4096]; return fn(fd, enact_tz_remap(p, b, sizeof b), s, f);
}
int fstatat(int fd, const char *p, struct stat *s, int f) {
    static int (*fn)(int, const char *, struct stat *, int);
    if (!fn) fn = dlsym(RTLD_NEXT, "fstatat");
    char b[4096]; return fn(fd, enact_tz_remap(p, b, sizeof b), s, f);
}
int fstatat64(int fd, const char *p, struct stat64 *s, int f) {
    static int (*fn)(int, const char *, struct stat64 *, int);
    if (!fn) fn = dlsym(RTLD_NEXT, "fstatat64");
    char b[4096]; return fn(fd, enact_tz_remap(p, b, sizeof b), s, f);
}
DIR *opendir(const char *p) {
    static DIR *(*fn)(const char *);
    if (!fn) fn = dlsym(RTLD_NEXT, "opendir");
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b));
}
FILE *fopen(const char *p, const char *m) {
    static FILE *(*fn)(const char *, const char *);
    if (!fn) fn = dlsym(RTLD_NEXT, "fopen");
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b), m);
}
FILE *fopen64(const char *p, const char *m) {
    static FILE *(*fn)(const char *, const char *);
    if (!fn) fn = dlsym(RTLD_NEXT, "fopen64");
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b), m);
}
int open(const char *p, int f, ...) {
    static int (*fn)(const char *, int, mode_t);
    if (!fn) fn = dlsym(RTLD_NEXT, "open");
    mode_t m = 0; if (f & O_CREAT) { va_list a; va_start(a, f); m = va_arg(a, int); va_end(a); }
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b), f, m);
}
int open64(const char *p, int f, ...) {
    static int (*fn)(const char *, int, mode_t);
    if (!fn) fn = dlsym(RTLD_NEXT, "open64");
    mode_t m = 0; if (f & O_CREAT) { va_list a; va_start(a, f); m = va_arg(a, int); va_end(a); }
    char b[4096]; return fn(enact_tz_remap(p, b, sizeof b), f, m);
}
int openat(int fd, const char *p, int f, ...) {
    static int (*fn)(int, const char *, int, mode_t);
    if (!fn) fn = dlsym(RTLD_NEXT, "openat");
    mode_t m = 0; if (f & O_CREAT) { va_list a; va_start(a, f); m = va_arg(a, int); va_end(a); }
    char b[4096]; return fn(fd, enact_tz_remap(p, b, sizeof b), f, m);
}
