/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

/*
 * The hfim benchmark contract for a Zephyr app on a machine with no exit
 * device (PolarFire under QEMU has no sifive_test).
 *
 * fim_init() marks where the measured work starts: the golden counts how
 * often each instruction runs from here to fim_exit(), and the campaign
 * draws its injection points and hit counts from that window.
 *
 * fim_exit(code) marks the end. FIM stops at its breakpoint, reads the
 * observables and takes `code` as the exit code: 0 finished, 1 the
 * program's own check caught a fault (detected), >1 crash. Nothing after
 * the breakpoint matters, so it only loops.
 */
#ifndef FIM_ZEPHYR_H
#define FIM_ZEPHYR_H

void fim_init(void);
void fim_exit(int code) __attribute__((noreturn));

#endif
