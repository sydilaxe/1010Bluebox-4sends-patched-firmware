/* Routing add-on, screens (M4): split cue.
 *
 * Two new settings, defined, defaulted, saved and sent the way the firmware handles its own:
 * - CUE Mode (0x1da), a list (Stereo, Mono) on MAIN -> B under OUT 2 Mode. It lives in MAIN's
 *   settings, so the stock setter sends it to the audio core with target 0x0c, and projects save it
 *   under "cuemode".
 * - CUE B (0x1d9), a per-track send level with CUE's range (0-1000), saved as "aux1bsend". It lives
 *   in each track's settings, so the stock setter sends it with the track as target.
 * Project load resends every setting in those two sets by itself (0x08125630), so nothing more is
 * needed there.
 *
 * On the MIXER sends page, in CUE Mode Mono, pressing CUE while CUE is shown switches the faders to
 * CUE B (the button reads "CUE B"); pressing it again goes back to CUE. The page keeps CUE B as its
 * sends index 6, which the sends table (0x0814b7e8) maps to 0x1d9.
 *
 * Firmware routines are called at their addresses; docs/routing.md lists them. No state of its own:
 * everything is read from the firmware's settings and the page object.
 */
#include <stdint.h>

#define ID_CUEB 0x1d9u
#define ID_CUE_MODE 0x1dau
#define CH_MAIN 0x0cu
#define SETTINGS ((void *)0x300173d0u)
#define TYPE_SEND 8u                  /* CUE's own type: a 0-1000 send level */

#define FW(type, addr) ((type)((addr) | 1u))
#define def_value   FW(void (*)(void *, unsigned, unsigned, const char *, int, int, const char *), 0x08134c8cu)
#define def_list    FW(void (*)(void *, unsigned, const char *, const char *const *, int, const char *), 0x08134c38u)
#define set_add     FW(void (*)(void *, unsigned, int), 0x0812028eu)
#define get_setting FW(int (*)(void *, const uint16_t *, const uint16_t *, int *), 0x08121b50u)
#define mixer_select FW(void (*)(uint8_t *, unsigned), 0x0812e2e0u)
#define button_label FW(void (*)(void *, const char *), 0x0813820cu)
#define button_lit  FW(void (*)(void *, unsigned), 0x08138220u)

/* MIXER page object */
#define PAGE_MODE 0xd26cu             /* 0: Vol/Gain/Solo/Mute/Rec, 1: the sends */
#define PAGE_SENDS_INDEX 0xd274u      /* the sends row's selected index (0xd270 + mode * 4) */
#define PAGE_BUTTONS 0xbcc4u          /* three rows of six buttons, 0xa0 apart; row 0x3c0 apart */
#define BUTTON_SIZE 0xa0u
#define ROW_SIZE 0x3c0u
#define SEND_CUE 3u
#define SEND_CUEB 6u

static const char *const cue_modes[] = {"Stereo", "Mono"};

/* At 0x08135fec, in place of the defs builder's last definition (0x117): makes it, then ours. */
void rt_defs(void *table, unsigned id, unsigned type, const char *label, int min, int max, const char *key)
{
    def_value(table, id, type, label, min, max, key);
    def_value(table, ID_CUEB, TYPE_SEND, "CUE B:", 0, 1000, "aux1bsend");
    def_list(table, ID_CUE_MODE, "CUE Mode:", cue_modes, 2, "cuemode");
}

/* At 0x08120534, the last of a track's defaults (0x173): then CUE B, off. */
void rt_track_defaults(void *set, unsigned id, int value)
{
    set_add(set, id, value);
    set_add(set, ID_CUEB, 0);
}

/* At 0x08120848, the last of MAIN's defaults (0x162): then CUE Mode, Stereo. */
void rt_main_defaults(void *set, unsigned id, int value)
{
    set_add(set, id, value);
    set_add(set, ID_CUE_MODE, 0);
}

static int cue_mono(void)
{
    const uint16_t ch = CH_MAIN, id = ID_CUE_MODE;
    int v = 0;
    get_setting(SETTINGS, &ch, &id, &v);
    return v != 0;
}

static void cue_button(uint8_t *page, int cueb)
{
    uint8_t *b = page + PAGE_BUTTONS + SEND_CUE * BUTTON_SIZE;
    for (unsigned row = 1; row < 3; row++)        /* rows 1 and 2 are the sends */
        button_label(b + row * ROW_SIZE, cueb ? "CUE B" : "CUE");
    if (cueb)
        for (unsigned row = 0; row < 3; row++)    /* as the page lights a selection: all three rows */
            button_lit(b + row * ROW_SIZE, 1);
}

/* At 0x0812e6a4, the page's setup reselecting what was selected (and from rt_select_button). */
void rt_select(uint8_t *page, unsigned index)
{
    int sends = *(uint32_t *)(page + PAGE_MODE) != 0;
    if (sends && index == SEND_CUEB && !cue_mono())
        index = SEND_CUE;
    mixer_select(page, index);
    if (sends)
        cue_button(page, index == SEND_CUEB);
}

/* At 0x0812e4d8, a button press (index 0-5). CUE pressed while CUE is shown, in Mono: CUE B. */
void rt_select_button(uint8_t *page, unsigned index)
{
    if (*(uint32_t *)(page + PAGE_MODE) != 0 && index == SEND_CUE
        && *(uint32_t *)(page + PAGE_SENDS_INDEX) == SEND_CUE && cue_mono())
        index = SEND_CUEB;
    rt_select(page, index);
}

/* At 0x0812dfa0, in place of "bhs.w 0x812ddfc" (a fader's send id >= 0x174: no styling): CUE B's
 * faders get CUE's colour. r3 is the id, r6 the fader; 0x0812ddfc is the function's return. */
__attribute__((naked)) void rt_fader_hook(void)
{
    __asm volatile(
        "movw r2, #0x1d9\n"
        "cmp r3, r2\n"
        "bne 1f\n"
        "mov r0, r6\n"
        "movs r1, #2\n"
        "ldr r3, =0x0812d709\n"
        "blx r3\n"
        "1:\n"
        "ldr r3, =0x0812ddfd\n"
        "bx r3\n"
        ".ltorg\n");
}
