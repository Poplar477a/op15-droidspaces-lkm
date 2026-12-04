#!/usr/bin/env python3
"""Red/green harness: extracted C fixtures compiled and run; contract layer is source text only."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DL = REPO / "src" / "droid_lkm" / "src"
WSL_DISTRO = os.environ.get("KOLKM_WSL_DISTRO", "Ubuntu-26.04")
SOURCE_MODE = "worktree"

USERNS = "misc/userns/userns_core.c"
COMPAT = "compat/ds_compat.c"
COMPAT_H = "compat/ds_compat.h"
VENDOR_MAIN = "compat/vendor/compat_main.c"
DDL_HIT = "compat/vendor/ddl_hit.c"
DS_TI = "main/core/ds_ti.c"
DS_TI_H = "main/core/ds_ti.h"
MAIN = "main/core/main.c"
IPCNS_H = "main/ipcns/ds_ipcns.h"
IPCNS = "main/ipcns/ipcns.c"
MQ_SYSCTL = "main/ipcns/mqueue/ipc_mq_sysctl.c"
IPC_SYSCTL = "main/ipcns/sysctl/ipc_sysctl.c"

results: list[tuple[str, str, str, str]] = []


def add(layer: str, cid: str, ok: bool, why: str) -> None:
    results.append((layer, cid, "PASS" if ok else "FAIL", why))


def read(rel: str) -> str:
    if SOURCE_MODE == "head":
        out = subprocess.run(
            ["git", "-C", str(REPO), "show", f"HEAD:src/droid_lkm/src/{rel}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if out.returncode:
            raise ExtractError(f"git show HEAD:{rel} failed: {out.stderr.strip()[:120]}")
        return out.stdout.replace("\r\n", "\n")
    return (DL / rel).read_text(encoding="utf-8").replace("\r\n", "\n")


class ExtractError(Exception):
    pass


def extract_function(text: str, name: str, rel: str) -> str:
    sig = re.compile(r"^[A-Za-z_][A-Za-z0-9_ \t\*]*\b" + re.escape(name) + r"\s*\(")
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if not line or line[0] in " \t#/*":
            continue
        if not sig.match(line):
            continue
        body = i
        while body < len(lines) and "{" not in lines[body]:
            body += 1
        if body >= len(lines):
            continue
        depth = 0
        opened = False
        out: list[str] = []
        for k in range(i, len(lines)):
            out.append(lines[k])
            step = lines[k].count("{") - lines[k].count("}")
            opened = opened or step > 0
            if not opened:
                continue
            depth += step
            if depth == 0:
                return "\n".join(out)
    raise ExtractError(f"{name} not found in {rel}")


def extract_enum(text: str, name: str, rel: str) -> str:
    m = re.search(r"^enum " + re.escape(name) + r" \{.*?^\};", text, re.M | re.S)
    if not m:
        raise ExtractError(f"enum {name} not found in {rel}")
    return m.group(0)


def extract_macro(text: str, name: str, rel: str) -> str:
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if not line.startswith(f"#define {name}"):
            continue
        out = [line]
        j = i
        while out[-1].rstrip().endswith("\\"):
            j += 1
            if j >= len(lines):
                break
            out.append(lines[j])
        return "\n".join(out)
    raise ExtractError(f"macro {name} not found in {rel}")


PRELUDE_COMMON = """\
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>

typedef unsigned char u8;
typedef unsigned int u32;

#ifndef KERNEL_VERSION
#define KERNEL_VERSION(a, b, c) (((a) << 16) + ((b) << 8) + (c))
#endif
#ifndef LINUX_VERSION_CODE
#define LINUX_VERSION_CODE KERNEL_VERSION(6, 12, 0)
#endif
#ifndef BIT
#define BIT(nr) (1UL << (nr))
#endif

static void report(const char *id, int ok, const char *why)
{
	printf("CASE %s %s %s\\n", id, ok ? "PASS" : "FAIL", why);
}
"""

USERNS_TAIL = """
int main(void)
{
	struct droid_lkm_userns a, b;
	struct user_namespace kern;
	char why[96];
	int r_a, r_b, r_k, r_n;

	init_list_head(&droid_lkm_userns_list);
	init_list_head(&a.link);
	init_list_head(&b.link);
	a.uns.ns.ops = droid_lkm_userns_ops();
	b.uns.ns.ops = droid_lkm_userns_ops();
	kern.ns.ops = &kernel_userns_ops;
	list_add_tail(&a.link, &droid_lkm_userns_list);
	list_add_tail(&b.link, &droid_lkm_userns_list);

	lock_calls = 0;
	r_n = droid_lkm_userns_is_ours(NULL);
	r_a = droid_lkm_userns_is_ours(&a.uns);
	r_b = droid_lkm_userns_is_ours(&b.uns);
	r_k = droid_lkm_userns_is_ours(&kern);

	snprintf(why, sizeof(why), "returned %d, lock_calls %d", r_n, lock_calls);
	report("U-NULL", !r_n, why);

	snprintf(why, sizeof(why), "lock_calls %d after 4 lookups", lock_calls);
	report("U-NO-SLEEP", lock_calls == 0, why);

	snprintf(why, sizeof(why), "ours a=%d b=%d", r_a, r_b);
	report("U-OURS", r_a && r_b, why);

	snprintf(why, sizeof(why), "kernel ns reported %d", r_k);
	report("U-KERNEL-NS", !r_k, why);

	/* a module namespace dropped from the list is still marked by ns.ops */
	list_del_init(&b.link);
	r_b = droid_lkm_userns_is_ours(&b.uns);
	snprintf(why, sizeof(why), "unlisted module ns reported %d", r_b);
	report("U-OPS-MARK", r_b, why);

	/* the list path stays for the callers that may sleep, so it must still resolve */
	lock_calls = 0;
	report("U-LIST-FIND", droid_lkm_userns_by_ns(&a.uns) == &a,
	       "by_ns resolves through the retained list");
	report("U-LIST-NULL", droid_lkm_userns_by_ns(NULL) == NULL, "by_ns keeps its NULL guard");
	snprintf(why, sizeof(why), "lock_calls %d, want 2", lock_calls);
	report("U-LIST-LOCKS", lock_calls == 2, why);

	return 0;
}
"""


def fixture_userns() -> str:
    src = read(USERNS)
    return (
        PRELUDE_COMMON
        + """
struct proc_ns_operations {
	const char *name;
	int type;
};

struct ns_common {
	const struct proc_ns_operations *ops;
};

struct user_namespace {
	struct ns_common ns;
};

struct list_head {
	struct list_head *next, *prev;
};

struct droid_lkm_userns {
	struct user_namespace uns;
	struct list_head link;
};

#define container_of(ptr, type, member) \\
	((type *)((char *)(ptr) - offsetof(type, member)))
#define LIST_HEAD_INIT(name) { &(name), &(name) }
#define LIST_HEAD(name) struct list_head name = LIST_HEAD_INIT(name)
#define list_entry(ptr, type, member) container_of(ptr, type, member)
#define list_for_each_entry(pos, head, member)                         \\
	for (pos = list_entry((head)->next, __typeof__(*pos), member);  \\
	     &pos->member != (head);                                     \\
	     pos = list_entry(pos->member.next, __typeof__(*pos), member))

static void init_list_head(struct list_head *head)
{
	head->next = head;
	head->prev = head;
}

static void list_add_tail(struct list_head *new, struct list_head *head)
{
	new->prev = head->prev;
	new->next = head;
	head->prev->next = new;
	head->prev = new;
}

static void list_del_init(struct list_head *entry)
{
	entry->prev->next = entry->next;
	entry->next->prev = entry->prev;
	init_list_head(entry);
}

static int lock_calls;
static int droid_lkm_userns_lock;

static void mutex_lock(int *lock)
{
	(void)lock;
	lock_calls++;
}

static void mutex_unlock(int *lock)
{
	(void)lock;
	lock_calls++;
}

static const struct proc_ns_operations module_userns_ops = { "user", 1 };
static const struct proc_ns_operations kernel_userns_ops = { "user", 1 };

const struct proc_ns_operations *droid_lkm_userns_ops(void)
{
	return &module_userns_ops;
}

LIST_HEAD(droid_lkm_userns_list);
"""
        + extract_function(src, "droid_lkm_userns_is_ours", USERNS)
        + "\n"
        + extract_function(src, "droid_lkm_userns_by_ns", USERNS)
        + USERNS_TAIL
    )


LAYOUT_TAIL = """
int main(void)
{
	char why[96];
	int rc = 0;

	droid_lkm_fields = calloc(DROID_LKM_FIELD_COUNT, sizeof(*droid_lkm_fields));
	if (!droid_lkm_fields)
		return 2;

	droid_lkm_fields[DROID_LKM_F_IPC_NS_MQ_SET].build = 96;
	droid_lkm_fields[DROID_LKM_F_IPC_NS_MQ_SET].live = 112;
	droid_lkm_fields[DROID_LKM_F_IPC_NS_USER_NS].build = 16;
	droid_lkm_fields[DROID_LKM_F_IPC_NS_USER_NS].live = 24;

	droid_lkm_ipcns_kernel_owned = true;
	snprintf(why, sizeof(why), "ipcns_off(mq_set)=%u want live 112",
		 droid_lkm_ipcns_off(DROID_LKM_F_IPC_NS_MQ_SET));
	report("O-KERNEL-USESLIVE",
	       droid_lkm_ipcns_off(DROID_LKM_F_IPC_NS_MQ_SET) == 112, why);

	droid_lkm_ipcns_kernel_owned = false;
	snprintf(why, sizeof(why), "ipcns_off(mq_set)=%u want build 96",
		 droid_lkm_ipcns_off(DROID_LKM_F_IPC_NS_MQ_SET));
	report("O-MODULE-USESBUILD",
	       droid_lkm_ipcns_off(DROID_LKM_F_IPC_NS_MQ_SET) == 96, why);

	droid_lkm_fields[DROID_LKM_F_IPC_NS_MQ_SET].live = 120;
	snprintf(why, sizeof(why), "build_off=%u after live moved to 120",
		 droid_lkm_layout_build_off(DROID_LKM_F_IPC_NS_MQ_SET));
	report("O-BUILD-IGNORES-LIVE",
	       droid_lkm_layout_build_off(DROID_LKM_F_IPC_NS_MQ_SET) == 96, why);

	snprintf(why, sizeof(why),
		 "build_off(COUNT)=%u build_off(COUNT+64)=%u off(COUNT)=%u",
		 droid_lkm_layout_build_off(DROID_LKM_FIELD_COUNT),
		 droid_lkm_layout_build_off(DROID_LKM_FIELD_COUNT + 64),
		 droid_lkm_layout_off(DROID_LKM_FIELD_COUNT));
	report("O-BAD-ID",
	       droid_lkm_layout_build_off(DROID_LKM_FIELD_COUNT) == 0 &&
	       droid_lkm_layout_build_off(DROID_LKM_FIELD_COUNT + 64) == 0 &&
	       droid_lkm_layout_off(DROID_LKM_FIELD_COUNT) == 0 &&
	       droid_lkm_ipcns_off(DROID_LKM_FIELD_COUNT) == 0, why);

	free(droid_lkm_fields);
	return rc;
}
"""


def fixture_offsets() -> str:
    ti = read(DS_TI)
    ti_h = read(DS_TI_H)
    ipc = read(IPCNS)
    return (
        PRELUDE_COMMON
        + """
struct ds_compat_field {
	const char *type;
	const char *member;
	u32 build;
	u32 live;
	u8 state;
};

"""
        + extract_enum(ti_h, "droid_lkm_field_id", DS_TI_H)
        + """

/* heap so an unguarded id is a heap-buffer-overflow, not a silent read */
static struct ds_compat_field *droid_lkm_fields;
static bool droid_lkm_ipcns_kernel_owned;

"""
        + extract_function(ti, "droid_lkm_layout_build_off", DS_TI)
        + "\n"
        + extract_function(ti, "droid_lkm_layout_off", DS_TI)
        + "\n"
        + extract_function(ipc, "droid_lkm_ipcns_off", IPCNS)
        + LAYOUT_TAIL
    )


TI_TAIL = """
static struct ds_compat_field layout_fields[2];
static struct ds_compat_type layout_types[1];

int main(void)
{
	struct ds_compat_layout l = {
		.module = "fixture",
		.fields = layout_fields,
		.nfields = 2,
		.types = layout_types,
		.ntypes = 1,
	};
	char why[128];
	int first, second;

	layout_fields[0].type = "ipc_namespace";
	layout_fields[0].member = "mq_set";
	layout_fields[0].build = 96;
	layout_fields[1].type = "ipc_namespace";
	layout_fields[1].member = "user_ns";
	layout_fields[1].build = 16;
	layout_types[0].name = "pid_namespace";
	layout_types[0].build = 640;

	first = ds_compat_layout_init(&l);
	second = ds_compat_layout_init(&l);
	snprintf(why, sizeof(why),
		 "ti_init called %d times for two layout inits (ok=%d,%d)",
		 ti_init_calls, first, second);
	report("T-NO-DOUBLE-INIT", ti_init_calls == 1 && first && second, why);

	ds_compat_layout_exit();
	snprintf(why, sizeof(why),
		 "ti_exit calls %d, ti_ready %d", ti_exit_calls, ti_ready());
	report("T-EXIT-RELEASES", ti_exit_calls == 1 && !ti_ready(), why);

	first = ds_compat_layout_init(&l);
	snprintf(why, sizeof(why),
		 "ti_init calls %d after re-init (ok=%d, ready=%d)",
		 ti_init_calls, first, ti_ready());
	report("T-REINIT", ti_init_calls == 2 && first && ti_ready(), why);

	/* the ds_ti wrapper, not just ds_compat, has to reach ti_exit */
	droid_lkm_layout_exit();
	snprintf(why, sizeof(why),
		 "ti_exit calls %d, ti_ready %d through droid_lkm_layout_exit",
		 ti_exit_calls, ti_ready());
	report("T-DSTI-CHAIN", ti_exit_calls == 2 && !ti_ready(), why);

	return 0;
}
"""


def fixture_ti_lifecycle() -> str:
    src = read(COMPAT)
    return (
        PRELUDE_COMMON
        + """
#define BTF_KIND_STRUCT 4

enum ds_compat_state {
	DS_COMPAT_OK = 0,
	DS_COMPAT_NO_TYPE,
	DS_COMPAT_NO_MEMBER,
	DS_COMPAT_DIFFERS,
	DS_COMPAT_UNVERIFIED,
	DS_COMPAT_ANCHORED,
	DS_COMPAT_VERIFIED,
	DS_COMPAT_MANUAL,
	DS_COMPAT_BUILD,
};

struct ds_compat_field {
	const char *type;
	const char *member;
	u32 build;
	u32 live;
	u8 state;
};

struct ds_compat_type {
	const char *name;
	u32 build;
	u32 live;
	u8 state;
};

struct ds_compat_layout {
	const char *module;
	struct ds_compat_field *fields;
	unsigned int nfields;
	struct ds_compat_type *types;
	unsigned int ntypes;
};

struct ti_ctx;

struct ti_resolver {
	unsigned long (*name_to_addr)(const char *name);
};

static int ti_init_calls;
static int ti_exit_calls;
static int ti_ready_flag;

static unsigned long ds_compat_sym(const char *name)
{
	(void)name;
	return 0;
}

int ti_init(struct ti_resolver *res)
{
	(void)res;
	ti_init_calls++;
	ti_ready_flag = 1;
	return 0;
}

void ti_exit(void)
{
	ti_exit_calls++;
	ti_ready_flag = 0;
}

bool ti_ready(void)
{
	return ti_ready_flag;
}

bool ti_btf_available(void)
{
	return true;
}

struct ti_ctx *ti_base(void)
{
	return (struct ti_ctx *)1;
}

int ti_type_by_name(const struct ti_ctx *ctx, const char *name, u32 kind_mask,
		    u32 *out)
{
	(void)ctx;
	(void)name;
	(void)kind_mask;
	*out = 7;
	return 0;
}

u32 ti_type_size(const struct ti_ctx *ctx, u32 id)
{
	(void)ctx;
	(void)id;
	return 128;
}

int ti_member_off(const struct ti_ctx *ctx, u32 id, const char *member,
		   u32 *bit_off, u32 *bit_sz)
{
	(void)ctx;
	(void)id;
	(void)member;
	*bit_off = 96 * 8;
	*bit_sz = 64;
	return 0;
}

bool ds_compat_layout_anchor(struct ds_compat_layout *l)
{
	(void)l;
	return true;
}

#define ds_compat_warn(fmt, ...) fixture_log(fmt, ##__VA_ARGS__)
#define ds_compat_info(fmt, ...) fixture_log(fmt, ##__VA_ARGS__)
static void fixture_log(const char *fmt, ...)
{
	(void)fmt;
}
"""
        + extract_function(src, "ds_compat_layout_unverified", COMPAT)
        + "\n"
        + extract_function(src, "ds_compat_layout_init", COMPAT)
        + "\n"
        + extract_function(src, "ds_compat_layout_exit", COMPAT)
        + "\n"
        + extract_function(read(DS_TI), "droid_lkm_layout_exit", DS_TI)
        + TI_TAIL
    )


LIFECYCLE_PRELUDE = """\
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#define __init
#define __exit
#define __nocfi
#define noinline
#ifndef EOPNOTSUPP
#define EOPNOTSUPP 95
#endif

static const char *steps[64];
static int nsteps;
static char fail_at[48];
static char detail[512];
static int layout_trusted_ret = 1;

static struct hk_cfg {
	int placeholder;
};

static struct hk_cfg droid_lkm_hk_cfg;
static bool droid_lkm_mqueue_fs_up;

static int log_step(const char *name)
{
	if (nsteps < (int)(sizeof(steps) / sizeof(steps[0])))
		steps[nsteps++] = name;
	return 0;
}

static int injected(const char *name)
{
	return fail_at[0] != '\\0' && strcmp(fail_at, name) == 0;
}

static int count_of(const char *name)
{
	int i, n = 0;

	for (i = 0; i < nsteps; i++)
		if (strcmp(steps[i], name) == 0)
			n++;
	return n;
}

static int first_of(const char *name)
{
	int i;

	for (i = 0; i < nsteps; i++)
		if (strcmp(steps[i], name) == 0)
			return i;
	return -1;
}

static void say(int ret)
{
	int off = snprintf(detail, sizeof(detail), "ret=%d seq=", ret);
	int i;

	for (i = 0; i < nsteps && off < (int)sizeof(detail) - 48; i++)
		off += snprintf(detail + off, sizeof(detail) - off, "%s%s",
				i ? "," : "", steps[i]);
}

static void reset(const char *fail, int trusted)
{
	nsteps = 0;
	memset(fail_at, 0, sizeof(fail_at));
	if (fail)
		snprintf(fail_at, sizeof(fail_at), "%s", fail);
	layout_trusted_ret = trusted;
}

"""

SWALLOW = '((void)0)'
LOG_TRUE = '(log_step("%s"), 1)'
LOG_FALSE = '(log_step("%s"), 0)'

CALL_TOKEN = re.compile(r"\b([a-z_][a-z0-9_]*)\s*\(")
CALL_SKIP = {"if", "for", "while", "switch", "sizeof", "return", "do", "else"}


def auto_stubs(body: str, overrides: dict[str, str], skip: set[str]) -> str:
    seen: list[str] = []
    for m in CALL_TOKEN.finditer(body):
        n = m.group(1)
        if n in CALL_SKIP or n in overrides or n in skip or n in seen:
            continue
        seen.append(n)
    lines = [
        f'#define {n}(...) (log_step("{n}"), injected("{n}") ? -22 : 0)'
        for n in seen
    ]
    lines += [f"#define {n}(...) {d}" for n, d in overrides.items()]
    return "\n".join(lines) + "\n\n"


def fixture_main_lifecycle() -> str:
    src = read(MAIN)
    init = extract_function(src, "droid_lkm_init", MAIN)
    ex = extract_function(src, "droid_lkm_exit", MAIN)
    overrides = {
        "droid_lkm_info": SWALLOW,
        "droid_lkm_warn": SWALLOW,
        "droid_lkm_err": SWALLOW,
        "droid_lkm_layout_trusted": '(log_step("droid_lkm_layout_trusted"), '
        "layout_trusted_ret)",
        "ds_hook_critical_ok": LOG_TRUE % "ds_hook_critical_ok",
        "ds_hook_degrade_enabled": LOG_FALSE % "ds_hook_degrade_enabled",
    }
    body = init + "\n" + ex
    tail = """
int main(void)
{
	int ret;

	reset("droid_lkm_caps_init", 1);
	ret = droid_lkm_init();
	say(ret);
	report("M-FAIL-CAPS",
	       ret == -22 && count_of("droid_lkm_layout_init") == 1 &&
	       count_of("droid_lkm_layout_exit") == 1 &&
	       count_of("hk_init") == 0 && count_of("hk_exit") == 0 &&
	       count_of("ds_hook_exit") == 0, detail);

	reset("droid_lkm_munmap_init", 1);
	ret = droid_lkm_init();
	say(ret);
	report("M-FAIL-MUNMAP",
	       ret == -22 && count_of("droid_lkm_layout_exit") == 1 &&
	       count_of("ds_hook_exit") == 0, detail);

	reset("hk_init", 1);
	ret = droid_lkm_init();
	say(ret);
	report("M-FAIL-HK",
	       ret == -22 && count_of("droid_lkm_layout_exit") == 1 &&
	       count_of("hk_exit") == 0 && count_of("ds_hook_exit") == 0, detail);

	reset("droid_lkm_ipcns_init", 1);
	ret = droid_lkm_init();
	say(ret);
	report("M-FAIL-IPCNS",
	       ret == -22 && count_of("droid_lkm_layout_exit") == 1 &&
	       first_of("droid_lkm_ipcns_init") >= 0 &&
	       first_of("droid_lkm_pidns_exit") < first_of("ds_hook_exit") &&
	       first_of("ds_hook_exit") < first_of("hk_exit") &&
	       first_of("hk_exit") < first_of("droid_lkm_layout_exit"), detail);

	reset("droid_lkm_slot_init", 1);
	ret = droid_lkm_init();
	say(ret);
	report("M-FAIL-DEEPEST",
	       ret == -22 &&
	       first_of("droid_lkm_slot_exit") <
	       first_of("droid_lkm_ipcns_exit") &&
	       first_of("droid_lkm_ipcns_exit") <
	       first_of("droid_lkm_pidns_exit") &&
	       first_of("droid_lkm_pidns_exit") < first_of("ds_hook_exit") &&
	       first_of("ds_hook_exit") < first_of("hk_exit") &&
	       first_of("hk_exit") < first_of("droid_lkm_layout_exit"), detail);

	reset(NULL, 1);
	ret = droid_lkm_init();
	say(ret);
	report("M-SUCCESS", ret == 0 && count_of("droid_lkm_layout_exit") == 0,
	       detail);

	reset(NULL, 0);
	ret = droid_lkm_init();
	say(ret);
	report("M-SUCCESS-UNTRUSTED",
	       ret == 0 && first_of("droid_lkm_slot_init") < 0 &&
	       count_of("droid_lkm_layout_exit") == 0, detail);

	reset(NULL, 1);
	droid_lkm_exit();
	say(0);
	report("X-ONCE-LAST",
	       count_of("droid_lkm_layout_exit") == 1 &&
	       first_of("droid_lkm_ipcns_exit") < first_of("ds_hook_exit") &&
	       first_of("ds_hook_exit") < first_of("hk_exit") &&
	       first_of("droid_lkm_layout_exit") == nsteps - 1, detail);

	return 0;
}
"""
    return (
        PRELUDE_COMMON
        + LIFECYCLE_PRELUDE
        + auto_stubs(body, overrides, {"droid_lkm_init", "droid_lkm_exit"})
        + body
        + tail
    )


def fixture_vendor_lifecycle() -> str:
    src = read(VENDOR_MAIN)
    init = extract_function(src, "droid_lkm_vendor_init", VENDOR_MAIN)
    ex = extract_function(src, "droid_lkm_vendor_exit", VENDOR_MAIN)
    overrides = {
        "pr_err": SWALLOW,
        "pr_info": SWALLOW,
    }
    body = init + "\n" + ex
    tail = """
int main(void)
{
	int ret;

	reset("dlc_ghost_init", 1);
	ret = droid_lkm_vendor_init();
	say(ret);
	report("V-FAIL-GHOST",
	       ret == -22 && count_of("dlc_ddl_hit_init") == 0 &&
	       count_of("ds_hook_exit") == 1 && count_of("hk_exit") == 1 &&
	       count_of("ds_compat_layout_exit") == 1 &&
	       first_of("ds_hook_exit") < first_of("hk_exit") &&
	       first_of("hk_exit") < first_of("ds_compat_layout_exit"), detail);

	reset(NULL, 1);
	ret = droid_lkm_vendor_init();
	say(ret);
	report("V-SUCCESS",
	       ret == 0 && count_of("dlc_ddl_hit_init") == 1 &&
	       count_of("ds_compat_layout_exit") == 0, detail);

	reset(NULL, 1);
	droid_lkm_vendor_exit();
	say(0);
	report("V-EXIT-LAST",
	       count_of("ds_compat_layout_exit") == 1 &&
	       first_of("dlc_ddl_hit_exit") < first_of("dlc_ghost_exit") &&
	       first_of("dlc_ghost_exit") < first_of("ds_hook_exit") &&
	       first_of("ds_hook_exit") < first_of("hk_exit") &&
	       first_of("ds_compat_layout_exit") == nsteps - 1, detail);

	return 0;
}
"""
    return (
        PRELUDE_COMMON
        + LIFECYCLE_PRELUDE
        + auto_stubs(
            body,
            overrides,
            {"droid_lkm_vendor_init", "droid_lkm_vendor_exit"},
        )
        + body
        + tail
    )


OWNERSHIP_C = """
#include <string.h>

struct ds_compat_field {
	const char *type;
	const char *member;
	u32 build;
	u32 live;
	u8 state;
};

@ENUM@

struct user_namespace {
	int magic;
};

struct ipc_namespace;
struct ctl_table_set;

struct ctl_table_header {
	struct ctl_table_set *set;
};

typedef struct {
	int val;
} kuid_t;

typedef struct {
	int val;
} kgid_t;

#define GLOBAL_ROOT_UID ((kuid_t){ 555 })
#define GLOBAL_ROOT_GID ((kgid_t){ 555 })

#define OBJ_SLACK 256
#define OBJ_SZ 512

static struct ds_compat_field *droid_lkm_fields;
static bool droid_lkm_ipcns_kernel_owned;
static struct user_namespace marker_ns_obj = { 0x5a5a };
static struct user_namespace *marker_ns = &marker_ns_obj;
static char *obj;
static char *img;
static char init_ipc_ns[OBJ_SZ];
static char detail[192];

/* the mocks only answer for the planted owner pointer, a wrong offset gets -1 */
static kuid_t make_kuid(struct user_namespace *uns, u32 val)
{
	(void)val;
	return (kuid_t){ uns == marker_ns ? 777 : -1 };
}

static kgid_t make_kgid(struct user_namespace *uns, u32 val)
{
	(void)val;
	return (kgid_t){ uns == marker_ns ? 888 : -1 };
}

static bool uid_valid(kuid_t u)
{
	return u.val >= 0;
}

static bool gid_valid(kgid_t g)
{
	return g.val >= 0;
}

@LAYOUT_OFF@
@BUILD_OFF@
@IPCNS_OFF@
@NS_FIELD@
@INIT_NS_FIELD@
@CALLBACK@

static void own_case(const char *id, bool kernel_owned, int set_id, int usr_id,
		     u32 set_live, u32 set_build, u32 usr_live, u32 usr_build,
		     bool planted_live)
{
	struct ctl_table_header head;
	kuid_t uid = (kuid_t){ 0 };
	kgid_t gid = (kgid_t){ 0 };
	u32 set_off = planted_live ? set_live : set_build;
	u32 usr_off = planted_live ? usr_live : usr_build;

	droid_lkm_ipcns_kernel_owned = kernel_owned;
	droid_lkm_fields[set_id].live = set_live;
	droid_lkm_fields[set_id].build = set_build;
	droid_lkm_fields[usr_id].live = usr_live;
	droid_lkm_fields[usr_id].build = usr_build;
	memset(img, 0, OBJ_SZ);
	*(void **)(img + usr_off) = (void *)marker_ns;
	head.set = (struct ctl_table_set *)(img + set_off);
	@CALLBACK_NAME@(&head, &uid, &gid);
	snprintf(detail, sizeof(detail),
		 "uid=%d gid=%d, want 777/888 (set planted at %u, user_ns at %u)",
		 uid.val, gid.val, set_off, usr_off);
	report(id, uid.val == 777 && gid.val == 888, detail);
}

static void initns_case(const char *id, int set_id, u32 set_live, u32 set_build,
			int usr_id, u32 usr_live, u32 usr_build)
{
	void *p;
	void *q;

	droid_lkm_ipcns_kernel_owned = true;
	droid_lkm_fields[set_id].live = set_live;
	droid_lkm_fields[set_id].build = set_build;
	droid_lkm_fields[usr_id].live = usr_live;
	droid_lkm_fields[usr_id].build = usr_build;
	p = @INIT_NS_FIELD_NAME@(set_id);
	q = @INIT_NS_FIELD_NAME@(usr_id);
	snprintf(detail, sizeof(detail), "offsets %ld/%ld, want %u/%u (init_ipc_ns is the module's own)",
		 (char *)p - init_ipc_ns, (char *)q - init_ipc_ns, set_build,
		 usr_build);
	report(id, p == (void *)(init_ipc_ns + set_build) &&
		   q == (void *)(init_ipc_ns + usr_build), detail);
}

int main(void)
{
	obj = calloc(1, OBJ_SLACK + OBJ_SZ);
	if (!obj)
		return 2;
	img = obj + OBJ_SLACK;
	droid_lkm_fields = calloc(DROID_LKM_FIELD_COUNT, sizeof(*droid_lkm_fields));
	if (!droid_lkm_fields)
		return 2;

	@CASES@

	free(droid_lkm_fields);
	free(obj);
	return 0;
}
"""


def fixture_ownership(rel: str, callback: str, set_const: str, prefix: str) -> str:
    ti = read(DS_TI)
    ti_h = read(DS_TI_H)
    ipc = read(IPCNS)
    src = read(rel)
    ns = 112 if prefix == "I" else 200
    nb = 96 if prefix == "I" else 176
    body = (
        OWNERSHIP_C.replace("@ENUM@", extract_enum(ti_h, "droid_lkm_field_id", DS_TI_H))
        .replace("@LAYOUT_OFF@", extract_function(ti, "droid_lkm_layout_off", DS_TI))
        .replace("@BUILD_OFF@", extract_function(ti, "droid_lkm_layout_build_off", DS_TI))
        .replace("@IPCNS_OFF@", extract_function(ipc, "droid_lkm_ipcns_off", IPCNS))
        .replace(
            "@NS_FIELD@",
            extract_macro(src, "DROID_LKM_NS_FIELD", rel),
        )
        .replace(
            "@INIT_NS_FIELD@",
            extract_macro(src, "DROID_LKM_INIT_NS_FIELD", rel),
        )
        .replace("@CALLBACK@", extract_function(src, callback, rel))
        .replace("@CALLBACK_NAME@", callback)
        .replace("@INIT_NS_FIELD_NAME@", "DROID_LKM_INIT_NS_FIELD")
    )
    driven = f"""\
own_case("{prefix}-OWN-KERNEL", true, {set_const},
\t DROID_LKM_F_IPC_NS_USER_NS, {ns}, {nb}, 24, 16, true);
own_case("{prefix}-OWN-MODULE", false, {set_const},
\t DROID_LKM_F_IPC_NS_USER_NS, {ns}, {nb}, 24, 16, false);
initns_case("{prefix}-INITNS-BUILD", {set_const}, {ns}, {nb},
\t   DROID_LKM_F_IPC_NS_USER_NS, 24, 16);
"""
    return PRELUDE_COMMON + body.replace("@CASES@", driven.rstrip("\n"))


BUILD_SH = """#!/bin/bash
set -u
SRC="$1"
NAME="$2"
WANT_CC="${3:-}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cp "$SRC/$NAME" "$WORK/" || { echo "COPY_FAILED"; exit 3; }
cd "$WORK" || exit 3
CC_BIN=""
for c in "$WANT_CC" "${CC:-}" gcc clang cc; do
	[ -n "$c" ] || continue
	command -v "$c" >/dev/null 2>&1 && { CC_BIN="$c"; break; }
done
if [ -z "$CC_BIN" ]; then
	echo "NO_COMPILER requested=$WANT_CC"
	exit 127
fi
echo "CC $CC_BIN"
ASAN="-fsanitize=address -fno-omit-frame-pointer"
if "$CC_BIN" -std=gnu11 -g -Wall -Wno-unused-variable -Wno-unused-function \\
	-Wno-unused-but-set-variable $ASAN "$NAME" -o run 2>asan_build.log; then
	echo "ASAN on"
elif "$CC_BIN" -std=gnu11 -g -Wall -Wno-unused-variable -Wno-unused-function \\
	-Wno-unused-but-set-variable "$NAME" -o run; then
	echo "ASAN off"
else
	echo "BUILD_FAILED"
	cat asan_build.log
	exit 3
fi
./run
rc=$?
echo "RUN_EXIT $rc"
exit $rc
"""


def wsl_path(p: Path) -> str:
    s = p.as_posix()
    m = re.match(r"^([A-Za-z]:)(/.*)$", s)
    if m:
        return "/mnt/" + m.group(1)[0].lower() + m.group(2)
    return s


def find_backend() -> tuple[str, str] | None:
    for c in ("cc", "gcc", "clang"):
        if shutil.which(c):
            return ("local", c)
    wsl = shutil.which("wsl.exe") or shutil.which("wsl")
    if wsl:
        return ("wsl", wsl)
    return None


class Runner:
    def __init__(self, backend: tuple[str, str], builddir: Path, cc: str = "") -> None:
        self.kind, self.tool = backend
        self.cc = cc or (backend[1] if backend[0] == "local" else "")
        self.builddir = builddir
        self.builddir.mkdir(parents=True, exist_ok=True)
        self.script = self.builddir / "build_fixture.sh"
        self.script.write_text(BUILD_SH, encoding="utf-8", newline="\n")

    def run(self, name: str, source: str) -> tuple[int, str]:
        path = self.builddir / name
        path.write_text(source, encoding="utf-8", newline="\n")
        if self.kind == "local":
            proc = subprocess.run(
                ["bash", str(self.script), str(self.builddir), name, self.cc],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        else:
            proc = subprocess.run(
                [
                    self.tool,
                    "-d",
                    WSL_DISTRO,
                    "--",
                    "bash",
                    wsl_path(self.script),
                    wsl_path(self.builddir),
                    name,
                    self.cc,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")

    def grade(self, label: str, name: str, source: str, expected: list[str]) -> None:
        try:
            code, out = self.run(name, source)
        except FileNotFoundError as exc:
            add(label, name + ":spawn", False, f"backend unavailable: {exc}")
            return
        cases = {}
        for line in out.splitlines():
            m = re.match(r"^CASE (\S+) (PASS|FAIL) ?(.*)$", line)
            if m:
                cases[m.group(1)] = (m.group(2) == "PASS", m.group(3))
        cc = next((l for l in out.splitlines() if l.startswith("CC ")), "CC ?")
        asan = next((l for l in out.splitlines() if l.startswith("ASAN")), "ASAN ?")
        tail = [l for l in out.strip().splitlines() if not l.startswith("CASE")]
        first = (tail[0] if tail else "empty")[:200]
        if code != 0:
            # a nonzero rc makes every verdict of this fixture unknown, printed CASE lines too
            reason = f"{cc}; {asan}; fixture process rc={code}: {first}"
            add(label, name + ":tool", False, reason)
            for cid in expected:
                add(label, cid, False, reason)
            return
        if not cases:
            add(label, name + ":tool", False, f"{cc}; {asan}; no CASE output: {first}")
            return
        for cid in expected:
            if cid not in cases:
                add(label, cid, False, "case missing from fixture run")
            else:
                ok, why = cases[cid]
                add(label, cid, ok, why or "ok")
        add(label, name + ":tool", True, f"{cc}; {asan}; rc=0")


def contract_scope() -> None:
    """Source-text guards for the parts of the sync that must not move; they prove no behaviour."""
    stray = []
    for f in sorted(DL.rglob("*.c")):
        if "ipcns_off(" in f.read_text(encoding="utf-8"):
            rel = f.relative_to(DL).as_posix()
            if rel not in (IPCNS, MQ_SYSCTL, IPC_SYSCTL):
                stray.append(rel)
    add(
        "contract",
        "N-IPCNS-OFF-SCOPED",
        not stray,
        f"ipcns_off used outside the ipc sysctl path: {stray}",
    )
    hits = 0
    for f in sorted((DL / "main" / "pidns").glob("*.c")):
        hits += f.read_text(encoding="utf-8").count("droid_lkm_layout_build_off")
    add(
        "contract",
        "N-PIDNS-UNTOUCHED",
        hits == 0,
        f"{hits} build_off uses leaked into kernel-object pidns accessors",
    )
    mq = read(MQ_SYSCTL)
    sysc = read(IPC_SYSCTL)
    add(
        "contract",
        "N-FIELD-CHECKS-KEPT",
        "droid_lkm_layout_ok(DROID_LKM_F_IPC_NS_MQ_SET)" in mq
        and "droid_lkm_layout_ok(DROID_LKM_F_IPC_NS_IPC_SET)" in sysc,
        "the existing layout_ok gating must stay around the sysctl registration",
    )



LAYER_NOTE = {
    "fixture/userns": "real droid_lkm_userns_is_ours and droid_lkm_userns_by_ns compiled "
                      "and run, lock calls counted",
    "fixture/offsets": "real layout_off/build_off/ipcns_off compiled and run under ASAN",
    "fixture/ipc-ownership": "real droid_lkm_ipc_set_ownership run against a planted "
                             "user_ns, live and build layouts differ",
    "fixture/mq-ownership": "real mq_set_ownership run against a planted user_ns, "
                            "live and build layouts differ",
    "fixture/ti-lifecycle": "real ds_compat_layout_init/exit and droid_lkm_layout_exit "
                            "against a stubbed Type_info, ti_init/ti_exit counted; "
                            "not real BTF teardown",
    "fixture/main-lifecycle": "real droid_lkm_init/droid_lkm_exit with collaborator calls "
                              "recorded in order; unwind order is observed, not inferred",
    "fixture/vendor-lifecycle": "real droid_lkm_vendor_init/exit call sequence recorded",
    "contract": "SOURCE TEXT ONLY: scope guard, it proves nothing about runtime behaviour",
}

FIXTURES: list[tuple[str, str, object, list[str], str]] = [
    ("fixture/userns", "f_userns.c", fixture_userns,
     ["U-NULL", "U-NO-SLEEP", "U-OURS", "U-KERNEL-NS", "U-OPS-MARK",
      "U-LIST-FIND", "U-LIST-NULL", "U-LIST-LOCKS"], ""),
    ("fixture/offsets", "f_offsets.c", fixture_offsets,
     ["O-KERNEL-USESLIVE", "O-MODULE-USESBUILD", "O-BUILD-IGNORES-LIVE", "O-BAD-ID"], ""),
    ("fixture/ipc-ownership", "f_ipc_ownership.c",
     lambda: fixture_ownership(IPC_SYSCTL, "droid_lkm_ipc_set_ownership",
                               "DROID_LKM_F_IPC_NS_IPC_SET", "I"),
     ["I-OWN-KERNEL", "I-OWN-MODULE", "I-INITNS-BUILD"], ""),
    ("fixture/mq-ownership", "f_mq_ownership.c",
     lambda: fixture_ownership(MQ_SYSCTL, "mq_set_ownership",
                               "DROID_LKM_F_IPC_NS_MQ_SET", "Q"),
     ["Q-OWN-KERNEL", "Q-OWN-MODULE", "Q-INITNS-BUILD"], ""),
    ("fixture/ti-lifecycle", "f_ti_lifecycle.c", fixture_ti_lifecycle,
     ["T-NO-DOUBLE-INIT", "T-EXIT-RELEASES", "T-REINIT", "T-DSTI-CHAIN"],
     " (stubbed Type_info, call counts only)"),
    ("fixture/main-lifecycle", "f_main_lifecycle.c", fixture_main_lifecycle,
     ["M-FAIL-CAPS", "M-FAIL-MUNMAP", "M-FAIL-HK", "M-FAIL-IPCNS",
      "M-FAIL-DEEPEST", "M-SUCCESS", "M-SUCCESS-UNTRUSTED", "X-ONCE-LAST"], ""),
    ("fixture/vendor-lifecycle", "f_vendor_lifecycle.c", fixture_vendor_lifecycle,
     ["V-FAIL-GHOST", "V-SUCCESS", "V-EXIT-LAST"], ""),
]


def graded(runner: Runner, label: str, name: str, build, expected: list[str],
           note: str) -> None:
    try:
        runner.grade(label, name, build(), expected)
    except ExtractError as exc:
        add(label, name + ":extract", False, f"{exc}{note}")


def main() -> int:
    global SOURCE_MODE

    if hasattr(sys.stdout, "reconfigure"):
        # a backend error can carry bytes the Windows console codec cannot encode
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="keep the fixture build dir")
    ap.add_argument("--cc", default=os.environ.get("KOLKM_CC", ""),
                    help="compiler the backend must use, empty means autodetect")
    ap.add_argument("--baseline", action="store_true",
                    help="read the sources from HEAD instead of the worktree (red run)")
    args = ap.parse_args()
    if args.baseline:
        SOURCE_MODE = "head"

    builddir = Path(tempfile.mkdtemp(prefix="kolkm_upstream_sync_"))
    backend = find_backend()
    if backend:
        runner = Runner(backend, builddir, args.cc)
        print(f"[toolchain] {backend[0]} ({backend[1]}) cc-request={args.cc or 'auto'}")
    else:
        runner = None
        add("toolchain", "CC-AVAILABLE", False,
            "no C compiler reachable (host cc/gcc/clang, no wsl.exe); "
            "no fixture ran, this is not a pass")
        print("[toolchain] none found; fixtures not run, no system packages installed")
    print(f"[sources] {SOURCE_MODE} [builddir] {builddir}")

    if runner:
        for label, name, build, expected, note in FIXTURES:
            graded(runner, label, name, build, expected, note)

    contract_scope()

    fails = 0
    last = None
    for layer, cid, status, why in results:
        if layer != last:
            print(f"\n--- {layer} ---")
            if layer in LAYER_NOTE:
                print(f"    note: {LAYER_NOTE[layer]}")
            last = layer
        mark = "ok  " if status == "PASS" else "FAIL"
        if status != "PASS":
            fails += 1
        print(f"[{mark}] {cid}: {why}")

    total = len(results)
    print(f"\n== {total - fails}/{total} checks pass, {fails} fail ==")
    if not args.keep:
        shutil.rmtree(builddir, ignore_errors=True)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
