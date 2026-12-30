#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <netdb.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

// NSS may block beyond the probe deadline and cannot safely be cancelled.
// A late worker retains its own storage and slot until getaddrinfo returns.
// Match the upper bound on network.max_concurrent, even across timed-out runs.
enum { MAX_WORKERS = 256, MAX_ANSWERS = 16 };
static atomic_uint workers;
struct lookup {
    atomic_uint refs;
    sem_t ready;
    char host[254];
    char answers[MAX_ANSWERS * INET6_ADDRSTRLEN];
    size_t used;
};

static void release(struct lookup *job) {
    if (atomic_fetch_sub(&job->refs, 1) == 1) {
        sem_destroy(&job->ready);
        free(job);
    }
}

static void *resolve(void *arg) {
    struct lookup *job = arg;
    struct addrinfo hints = {.ai_socktype = SOCK_STREAM}, *list;
    if (!getaddrinfo(job->host, NULL, &hints, &list)) {
        unsigned count = 0;
        for (struct addrinfo *p = list; p && count < MAX_ANSWERS; p = p->ai_next) {
            const void *addr;
            if (p->ai_family == AF_INET) addr = &((struct sockaddr_in *)p->ai_addr)->sin_addr;
            else if (p->ai_family == AF_INET6) addr = &((struct sockaddr_in6 *)p->ai_addr)->sin6_addr;
            else continue;
            char *text = job->answers + job->used;
            if (!inet_ntop(p->ai_family, addr, text, INET6_ADDRSTRLEN)) continue;
            job->used += strlen(text);
            job->answers[job->used++] = '\n';
            ++count;
        }
        freeaddrinfo(list);
    }
    sem_post(&job->ready);
    release(job);
    atomic_fetch_sub(&workers, 1);
    return NULL;
}

uint64_t vesper_resolve(const char *host, size_t len, uint64_t remaining, char *out, size_t cap) {
    struct timespec until;
    if (!len || len > 253 || memchr(host, 0, len) || !remaining || clock_gettime(CLOCK_MONOTONIC, &until)) return 0;
    until.tv_sec += remaining / 1000000000;
    until.tv_nsec += remaining % 1000000000;
    if (until.tv_nsec >= 1000000000) { ++until.tv_sec; until.tv_nsec -= 1000000000; }

    if (atomic_fetch_add(&workers, 1) >= MAX_WORKERS) goto unavailable;
    struct lookup *job = calloc(1, sizeof(*job));
    if (!job || sem_init(&job->ready, 0, 0)) { free(job); goto unavailable; }
    memcpy(job->host, host, len);
    atomic_init(&job->refs, 2);
    pthread_t thread;
    if (pthread_create(&thread, NULL, resolve, job)) {
        sem_destroy(&job->ready);
        free(job);
        goto unavailable;
    }
    pthread_detach(thread);
    int rc;
    do { rc = sem_clockwait(&job->ready, CLOCK_MONOTONIC, &until); } while (rc && errno == EINTR);
    size_t n = !rc && job->used <= cap ? job->used : 0;
    if (n) memcpy(out, job->answers, n);
    release(job);
    return n;

unavailable:
    atomic_fetch_sub(&workers, 1);
    return 0;
}
