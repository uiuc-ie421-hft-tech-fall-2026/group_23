// Linux helper for a single, bounded IIOD comparison. No daemon or IRQ changes.
// stdin: one 'R' byte after the timed interval. stdout: line-based handshake.
#define _GNU_SOURCE
#include <ctype.h>
#include <errno.h>
#include <dirent.h>
#include <poll.h>
#include <sched.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

enum { MAX_TASKS = 64 };
typedef struct {
    int id;
    unsigned long long born, ticks;
} task;
typedef struct {
    task entries[MAX_TASKS];
    int count;
} snapshot;
static int pid;
static volatile sig_atomic_t interrupted;

static void cancel(int sig) { interrupted = sig; }

static int positive_id(const char *s) {
    char *end;
    long n = strtol(s, &end, 10);
    return *s && !*end && n > 0 && n <= 4194304 ? (int)n : -1;
}

// Keep the daemon PID in the path. comm can contain spaces and parentheses.
static bool read_task(int tid, task *out) {
    char path[96], line[2048];
    snprintf(path, sizeof path, "/proc/%d/task/%d/stat", pid, tid);
    FILE *file = fopen(path, "r");
    if (!file) return false;
    bool ok = fgets(line, sizeof line, file) != NULL;
    fclose(file);
    errno = EINVAL;
    char *tail = ok ? strrchr(line, ')') : NULL;
    if (!tail || tail[1] != ' ') return false;
    task item = {.id = tid};
    char *state = NULL, *field = strtok_r(tail+2, " ", &state);
    for (int i = 3; i <= 22; ++i, field = strtok_r(NULL, " ", &state)) {
        if (!field) return false;
        if (i == 14 || i == 15 || i == 22) {
            char *end;
            unsigned long long value = strtoull(field, &end, 10);
            if (*end || !isdigit((unsigned char)*field)) return false;
            if (i == 22) item.born = value;
            else item.ticks += value;
        }
    }
    *out = item;
    return true;
}

static bool same_task(task original) {
    task now;
    return read_task(original.id, &now) && now.born == original.born;
}

static bool collect(snapshot *s) {
    char path[64];
    snprintf(path, sizeof path, "/proc/%d/task", pid);
    DIR *d = opendir(path);
    if (!d) return false;
    s->count = 0;
    bool ok = true;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(d);
        if (!entry) { ok = !errno; break; }
        int id = positive_id(entry->d_name);
        if (id <= 0) continue;
        if (s->count == MAX_TASKS) { ok = false; break; }
        if (read_task(id, &s->entries[s->count])) s->count++;
        else if (errno != ENOENT && errno != ESRCH) { ok = false; break; }
    }
    closedir(d);
    return ok && s->count > 0;
}

static const task *find(const snapshot *s, task key) {
    for (int i=0; i<s->count; i++)
        if (key.id == s->entries[i].id && key.born == s->entries[i].born)
            return &s->entries[i];
    return NULL;
}

static bool wait_quiet(int ms) {
    struct pollfd input = { .fd=STDIN_FILENO, .events=POLLIN };
    return !interrupted && poll(&input, 1, ms) == 0 && !interrupted;
}

static bool choose_worker(const snapshot *old, task *winner, unsigned long long *ticks) {
    snapshot first, last;
    if (!wait_quiet(500) || !collect(&first) || !wait_quiet(500) || !collect(&last))
        return false;
    unsigned long long best = 0, second = 0;
    for (int i=0; i<last.count; i++) {
        task candidate = last.entries[i];
        if (candidate.id == pid || find(old, candidate)) continue;
        const task *a = find(&first, candidate);
        if (!a || candidate.ticks < a->ticks) continue;
        unsigned long long delta = candidate.ticks - a->ticks;
        if (delta > best) {
            second = best;
            best = delta;
            *winner = candidate;
        } else if (delta > second) second = delta;
    }
    *ticks = best;
    long hz = sysconf(_SC_CLK_TCK);
    // At least 0.1 CPU seconds in the half-second sample, with a clear lead.
    return hz > 0 && best >= ((unsigned long long)hz+9)/10 && best > second*2;
}

static bool mask_matches(task t, const cpu_set_t *want) {
    cpu_set_t actual;
    CPU_ZERO(&actual);
    return same_task(t) && sched_getaffinity(t.id, sizeof actual, &actual) == 0
        && CPU_EQUAL(&actual, want) && same_task(t);
}

static bool recover(task t, const cpu_set_t *original, const cpu_set_t *pinned) {
    // Never restore a vanished/reused TID or overwrite a third party's mask.
    for (int i=0; i<3; i++) {
        if (mask_matches(t, original)) return true;
        if (mask_matches(t, pinned) && same_task(t) &&
            sched_setaffinity(t.id, sizeof *original, original) == 0 &&
            mask_matches(t, original)) return true;
        usleep(10000);
    }
    return false;
}

static int fail(const char *reason) {
    fprintf(stderr, "Affinity guard: %s\n", reason);
    return 1;
}

// Only a progressing capture may extend the 12-second idle timeout.
// The original worker identity and mask must hold at every heartbeat.
static bool wait_release(task leader, task worker, const cpu_set_t *want, int limit) {
    struct pollfd input = { .fd=STDIN_FILENO, .events=POLLIN };
    struct timespec start, now;
    if (clock_gettime(CLOCK_MONOTONIC, &start)) return false;
    for (int i=0; i<=limit; ++i) {
        char byte;
        if (clock_gettime(CLOCK_MONOTONIC, &now)) return false;
        long left = (limit==16 ? 72000 : 42000) - (now.tv_sec-start.tv_sec)*1000 -
                    (now.tv_nsec-start.tv_nsec)/1000000;
        if (left <= 0 || interrupted || poll(&input,1,left < 12000 ? (int)left : 12000) != 1 ||
            read(STDIN_FILENO,&byte,1) != 1 || interrupted ||
            !mask_matches(worker, want) || !same_task(leader)) return false;
        if (byte == 'R') return true;
        if (byte != 'K' || i == limit) return false;
        puts("ALIVE");
        if (fflush(stdout)) return false;
    }
    return false;
}

int main(int argc, char **argv) {
    const bool extended = argc == 4 && !strcmp(argv[3],"60");
    if ((!extended && argc != 3) || (pid = positive_id(argv[1])) < 1 ||
        (strcmp(argv[2], "auto") && strcmp(argv[2], "cpu1")))
        return fail("expected IIOD pid and auto or cpu1");
    const bool pin = !strcmp(argv[2], "cpu1");
    char path[64], exe[512];
    snprintf(path, sizeof path, "/proc/%d/exe", pid);
    ssize_t n = readlink(path, exe, sizeof exe - 1);
    if (n <= 0 || n >= (ssize_t)sizeof exe - 1) return fail("cannot identify IIOD");
    exe[n] = 0;
    if (!strrchr(exe,'/') || strcmp(strrchr(exe,'/'), "/iiod"))
        return fail("unexpected daemon executable");
    struct sigaction handler = {.sa_handler = cancel};
    sigemptyset(&handler.sa_mask);
    if (sigaction(SIGTERM, &handler, NULL) || sigaction(SIGINT, &handler, NULL) ||
        sigaction(SIGHUP, &handler, NULL) || sigaction(SIGPIPE, &handler, NULL))
        return fail("signal setup failed");

    snapshot old;
    task leader, worker = {0};
    unsigned long long ticks;
    if (!read_task(pid,&leader) || !collect(&old)) return fail("cannot snapshot idle threads");
    puts("READY 262144");
    if (fflush(stdout) || !choose_worker(&old, &worker, &ticks) ||
        !same_task(leader) || interrupted) return fail("no unambiguous new IIOD worker");

    cpu_set_t original, both, target;
    CPU_ZERO(&original);
    CPU_ZERO(&both); CPU_SET(0,&both); CPU_SET(1,&both);
    CPU_ZERO(&target); CPU_SET(1,&target);
    if (!same_task(worker) || sched_getaffinity(worker.id, sizeof original, &original) ||
        !CPU_EQUAL(&original, &both) || !mask_matches(worker, &original))
        return fail("worker must start with CPUs 0 and 1 allowed");
    if (interrupted || !same_task(worker)) return fail("identity changed");
    if (pin && sched_setaffinity(worker.id, sizeof target, &target))
        return fail("sched_setaffinity failed");

    // Every path from here passes through recovery, even if SSH goes away.
    const cpu_set_t *want = pin ? &target : &original;
    bool ok = !interrupted && mask_matches(worker, want);
    if (ok) {
        printf("ACTIVE %s %d %llu %llu\n", argv[2], worker.id, worker.born, ticks);
        ok = !fflush(stdout) && wait_release(leader, worker, want, extended ? 16 : (pin ? 8 : 0));
    }
    if (pin && !recover(worker,&original,&target)) return fail("RESTORE UNVERIFIED, check worker");
    if (!ok || interrupted || !mask_matches(worker,&original))
        return fail("interrupted, worker exited or trial mask changed");
    puts("RESTORED 0-1");
    return fflush(stdout) != 0;
}
