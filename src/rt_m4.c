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
 * CUE B (the button reads "CUE2"); pressing it again goes back to CUE. The page keeps CUE B as its
 * sends index 6, which the sends table (0x0814b7e8) maps to 0x1d9.
 *
 * On the TRACK page, in CUE Mode Mono, a tap on the CUE knob flips that knob between CUE and CUE2
 * (the tap still does what it did: the encoders move to that knob's row). The knob's own setting id is the state: the page's refresh
 * keeps whichever of the two the knob shows, and shows CUE again in Stereo.
 *
 * Firmware routines are called at their addresses; docs/routing.md lists them. No state of its own:
 * everything is read from the firmware's settings, the page objects and the knob.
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
#define knob_event  FW(int (*)(uint8_t *, const uint16_t *), 0x08127e98u)
#define knob_show   FW(void (*)(uint8_t *, unsigned, int, int), 0x08127b84u)
#define arrow_range FW(void (*)(uint8_t *, unsigned, float, float), 0x081413cau)
#define arrow_set   FW(void (*)(uint8_t *, unsigned, float, int), 0x08141398u)

#define ID_CUE 0x15du
#define UI_ROOT (*(uint8_t *volatile *)0x3000d9fcu)   /* the interface's pages, one allocation */
#define TRACK_PAGE 0x2ae18u           /* the TRACK page in it */
#define TRACK_CUE_KNOB 0xd6a8u        /* the TRACK page's CUE knob */
/* knob widget */
#define KNOB_CHANNEL 0x32u            /* u16: the track it edits */
#define KNOB_ID 0x94u                 /* u16: the setting it shows */
#define EV_TAP 0x169u                 /* knob event: tapped (the knob tells its page, 0x16a, which
                                         moves the encoders to its row) */
#define TRACK_BANK 0xebbcu            /* u32 in the TRACK page: the encoders' row, 1 = the sends row
                                         (FX1, FX2, CUE, OUT2, OUT3); a tap on a send knob in that row
                                         does nothing on stock (0x08132e38) */
#define BANK_SENDS 1u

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
    def_value(table, ID_CUEB, TYPE_SEND, "CUE2:", 0, 1000, "aux1bsend");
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
        button_label(b + row * ROW_SIZE, cueb ? "CUE2" : "CUE");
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

/* A MIXER fader's little arrows: one per send, set from the settings in the strip refresh (0x0812dde8):
 * 0 FX1, 1 FX2, 2 CUE, 3 OUT2, 4 OUT3, 5 PAN; the selected send's arrow is shown (0x08141402). Slot 6
 * is unused on stock: it becomes CUE2's. */
#define ARROW_CUEB 6u

/* In the strip refresh, right after the loop that sets arrows 0-4, in place of "mov.w sb, #0": sets
 * arrow 6 from the track's CUE2 (as the loop does, value / 1000 * 60 - 60), shown only in Mono. */
void rt_arrow_cueb(uint8_t *fader, const int16_t *ch)
{
    const uint16_t c = (uint16_t)*ch, id = ID_CUEB;
    int v = 0;
    int mono = cue_mono();
    get_setting(SETTINGS, &c, &id, &v);
    arrow_range(fader, ARROW_CUEB, -60.f, 0.f);
    arrow_set(fader, ARROW_CUEB, (float)v / 1000.f * 60.f - 60.f, mono);
}

__attribute__((naked)) void rt_arrow_hook(void)
{
    __asm volatile(
        "push {r0, r1, r2, r3, r12, lr}\n"
        "mov r0, r7\n"                 /* the fader (strip + 0x250) */
        "mov r1, r5\n"                 /* &the track */
        "bl rt_arrow_cueb\n"
        "pop {r0, r1, r2, r3, r12, lr}\n"
        "mov.w r9, #0\n"
        "bx lr\n");
}

/* At 0x0812dfa0, in place of "bhs.w 0x812ddfc" (a fader's send id >= 0x174: no arrow): with CUE2
 * selected, the faders show CUE2's arrow (0x0812d708). r3 is the id, r6 the strip; 0x0812ddfc is the
 * function's return. */
__attribute__((naked)) void rt_fader_hook(void)
{
    __asm volatile(
        "movw r2, #0x1d9\n"
        "cmp r3, r2\n"
        "bne 1f\n"
        "mov r0, r6\n"
        "movs r1, #6\n"
        "ldr r3, =0x0812d709\n"
        "blx r3\n"
        "1:\n"
        "ldr r3, =0x0812ddfd\n"
        "bx r3\n"
        ".ltorg\n");
}

static uint8_t *track_cue_knob(void)
{
    uint8_t *root = UI_ROOT;
    return root ? root + TRACK_PAGE + TRACK_CUE_KNOB : 0;
}

/* The id the TRACK page's CUE knob shows: CUE2 if it shows it now and CUE Mode is Mono, else CUE. */
unsigned rt_track_cue_id(void)
{
    uint8_t *k = track_cue_knob();
    if (k && *(uint16_t *)(k + KNOB_ID) == ID_CUEB && cue_mono())
        return ID_CUEB;
    return ID_CUE;
}

/* The knob widgets' event handler (their vtable, 0x0814af94): as before, then a second tap (event
 * 0x169) on the TRACK page's CUE knob in Mono, once the encoders are already on the sends row, flips
 * it between CUE and CUE2. The first tap only moves the encoders, as on stock. */
int rt_knob_event(uint8_t *knob, const uint16_t *ev)
{
    uint8_t *cue = track_cue_knob();
    int again = ev[0] == EV_TAP && knob == cue && cue &&
                *(uint32_t *)(cue - TRACK_CUE_KNOB + TRACK_BANK) == BANK_SENDS;
    int r = knob_event(knob, ev);
    if (again && cue_mono()) {
        uint16_t ch = *(uint16_t *)(knob + KNOB_CHANNEL);
        uint16_t id = *(uint16_t *)(knob + KNOB_ID) == ID_CUEB ? ID_CUE : ID_CUEB;
        int v = 0;
        get_setting(SETTINGS, &ch, &id, &v);
        knob_show(knob, id, v, 1);
    }
    return r;
}

/* In the TRACK page's refresh (0x08132900), in place of the three "movw rN, #0x15d" for the CUE knob:
 * the id it shows, in the same register, every other register kept. */
#define TRACK_ID_HOOK(reg, saved)                       \
    __attribute__((naked)) void rt_track_id_##reg(void) \
    {                                                   \
        __asm volatile(                                 \
            "push {" saved ", r12, lr}\n"               \
            "bl rt_track_cue_id\n"                      \
            "mov " #reg ", r0\n"                        \
            "pop {" saved ", r12, lr}\n"                \
            "bx lr\n");                                 \
    }
TRACK_ID_HOOK(r3, "r0, r1, r2, r4")
TRACK_ID_HOOK(r1, "r0, r2, r3, r4")
TRACK_ID_HOOK(r2, "r0, r1, r3, r4")
