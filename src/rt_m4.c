/* Routing add-on, screens (M4): split cue and the USB send.
 *
 * Two new settings, defined, defaulted, saved and sent the way the firmware handles its own:
 * - CUE Mode (0x1da), a list (Stereo, Mono) on MAIN -> B under OUT 2 Mode. It lives in MAIN's
 *   settings, so the stock setter sends it to the audio core with target 0x0c, and projects save it
 *   under "cuemode".
 * - CUE B (0x1d9), a per-track send level with CUE's range (0-1000), saved as "aux1bsend". It lives
 *   in each track's settings, so the stock setter sends it with the track as target.
 * Project load resends every setting in those two sets by itself (0x08125d68), so nothing more is
 * needed there.
 *
 * On the MIXER sends page, in CUE Mode Mono, pressing CUE while CUE is shown switches the faders to
 * CUE B (the button reads "CUE2"); pressing it again goes back to CUE. The page keeps CUE B as its
 * sends index 6, which the sends table (0x0814bec0) maps to 0x1d9.
 *
 * On the TRACK page, in CUE Mode Mono, a tap on the CUE knob flips that knob between CUE and CUE2
 * (the tap still does what it did: the encoders move to that knob's row). The knob's own setting id is the state: the page's refresh
 * keeps whichever of the two the knob shows, and shows CUE again in Stereo.
 *
 * The USB send, the same way: USB (0x1db), a per-track send level (0-1000, "usbsend"); USB Bus (0x1dc,
 * MAIN, Pre Fader / Post Fader, "usbmixtype", under USB Send); USB Send (0x203) gets a fourth choice,
 * BUS. On the MIXER sends page the OUT3 button is USB while OUT 2 Mode is Stereo (OUT3 isn't used
 * then), and in Mono pressing OUT3 while OUT3 is shown switches to USB (sends index 7). On the TRACK
 * page the OUT3 knob shows USB in Stereo, and in Mono a second tap flips it between OUT3 and USB.
 *
 * USB In (0x1dd, MAIN, OFF / 1-12, "usbintrack", under USB Rcv): the track that hears the USB return
 * (the audio core does the rest).
 *
 * USB MIDI (0x1de, OFF / ON, "usbmidi"): the bluebox's MIDI port on USB. One of the bluebox's own
 * settings, not a project's: a row on TOOLS after MIDIStopRcv, kept in settings.tml on the card.
 *
 * Firmware routines are called at their addresses; docs/routing.md lists them. No state of its own:
 * everything is read from the firmware's settings, the page objects and the knob.
 */
#include <stdint.h>

#define ID_CUEB 0x1d9u
#define ID_CUE_MODE 0x1dau
#define ID_USB 0x1dbu
#define ID_USB_TYPE 0x1dcu
#define ID_USB_SEND 0x203u
#define ID_USB_IN 0x1ddu
#define ID_USB_MIDI 0x1deu
#define ID_OUT2_MODE 0x18cu
#define ID_OUT3 0x15fu
#define CH_MAIN 0x0cu
#define SETTINGS ((void *)0x30017798u)
#define TYPE_SWITCH 4u                /* off / on, as MIDIStopRcv */
#define TYPE_SEND 8u                  /* CUE's own type: a 0-1000 send level */

#define FW(type, addr) ((type)((addr) | 1u))
#define def_value   FW(void (*)(void *, unsigned, unsigned, const char *, int, int, const char *), 0x081353c0u)
#define def_list    FW(void (*)(void *, unsigned, const char *, const char *const *, int, const char *), 0x0813536cu)
#define set_add     FW(void (*)(void *, unsigned, int), 0x081208a2u)
#define get_setting FW(int (*)(void *, const uint16_t *, const uint16_t *, int *), 0x08122150u)
#define mixer_select FW(void (*)(uint8_t *, unsigned), 0x0812ea18u)
#define button_label FW(void (*)(void *, const char *), 0x081388dcu)
#define button_lit  FW(void (*)(void *, unsigned), 0x081388f0u)
#define knob_event  FW(int (*)(uint8_t *, const uint16_t *), 0x081285d0u)
#define knob_show   FW(void (*)(uint8_t *, unsigned, int, int), 0x081282bcu)
#define arrow_range FW(void (*)(uint8_t *, unsigned, float, float), 0x08141a9au)
#define strip_arrow FW(void (*)(uint8_t *, unsigned), 0x0812de40u)
#define arrow_set   FW(void (*)(uint8_t *, unsigned, float, int), 0x08141a68u)

#define ID_CUE 0x15du
#define UI_ROOT (*(uint8_t *volatile *)0x3000ddb0u)   /* the interface's pages, one allocation */
#define TRACK_PAGE 0x2ae18u           /* the TRACK page in it */
#define TRACK_CUE_KNOB 0xd6a8u        /* the TRACK page's CUE knob */
#define TRACK_OUT3_KNOB 0xde48u       /* the TRACK page's OUT3 knob */
/* knob widget */
#define KNOB_CHANNEL 0x32u            /* u16: the track it edits */
#define KNOB_ID 0x94u                 /* u16: the setting it shows */
#define EV_TAP 0x169u                 /* knob event: tapped (the knob tells its page, 0x16a, which
                                         moves the encoders to its row) */
#define TRACK_BANK 0xebbcu            /* u32 in the TRACK page: the encoders' row, 1 = the sends row
                                         (FX1, FX2, CUE, OUT2, OUT3); a tap on a send knob in that row
                                         does nothing on stock (0x08133570) */
#define BANK_SENDS 1u

/* MIXER page object */
#define PAGE_MODE 0xd26cu             /* 0: Vol/Gain/Solo/Mute/Rec, 1: the sends */
#define PAGE_SENDS_INDEX 0xd274u      /* the sends row's selected index (0xd270 + mode * 4) */
#define PAGE_BUTTONS 0xbcc4u          /* three rows of six buttons, 0xa0 apart; row 0x3c0 apart */
#define BUTTON_SIZE 0xa0u
#define ROW_SIZE 0x3c0u
#define SEND_CUE 3u
#define SEND_CUEB 6u
#define SEND_OUT3 5u
#define SEND_USB 7u

static const char *const cue_modes[] = {"Stereo", "Mono"};
static const char *const usb_types[] = {"Pre Fader", "Post Fader"};
static const char *const usb_sends[] = {"MAIN", "CUE", "OUT2", "BUS"};
static const char *const usb_in_tracks[] = {"OFF", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12"};

/* At 0x081366d2, in place of the defs builder's last definition (0x117): makes it, then ours. */
void rt_defs(void *table, unsigned id, unsigned type, const char *label, int min, int max, const char *key)
{
    def_value(table, id, type, label, min, max, key);
    def_value(table, ID_CUEB, TYPE_SEND, "CUE2:", 0, 1000, "aux1bsend");
    def_list(table, ID_CUE_MODE, "CUE Mode:", cue_modes, 2, "cuemode");
    def_value(table, ID_USB, TYPE_SEND, "USB:", 0, 1000, "usbsend");
    def_list(table, ID_USB_TYPE, "USB Bus:", usb_types, 2, "usbmixtype");
    def_list(table, ID_USB_SEND, "USB Send:", usb_sends, 4, "usbsendsrc");  /* stock's, plus BUS */
    def_list(table, ID_USB_IN, "USB In:", usb_in_tracks, 13, "usbintrack");
    def_value(table, ID_USB_MIDI, TYPE_SWITCH, "USB MIDI:", 0, 1, "usbmidi");
}

/* At 0x08120b48, the last of a track's defaults (0x173): then CUE B, off. */
void rt_track_defaults(void *set, unsigned id, int value)
{
    set_add(set, id, value);
    set_add(set, ID_CUEB, 0);
    set_add(set, ID_USB, 0);
}

/* At 0x08120e5c, the last of MAIN's defaults (0x162): then CUE Mode, Stereo. */
void rt_main_defaults(void *set, unsigned id, int value)
{
    set_add(set, id, value);
    set_add(set, ID_CUE_MODE, 0);
    set_add(set, ID_USB_TYPE, 1);                 /* Post Fader */
    set_add(set, ID_USB_IN, 0);                   /* OFF */
}

/* At 0x081210aa, the last of the bluebox's own defaults (USB Rcv, 0x204): then USB MIDI, on. TOOLS lists
 * this set, settings.tml keeps it, and it is sent to the audio core (target 0x18) once read at start-up. */
void rt_global_defaults(void *set, unsigned id, int value)
{
    set_add(set, id, value);
    set_add(set, ID_USB_MIDI, 1);
}

static int cue_mono(void)
{
    const uint16_t ch = CH_MAIN, id = ID_CUE_MODE;
    int v = 0;
    get_setting(SETTINGS, &ch, &id, &v);
    return v != 0;
}

static int out2_mono(void)
{
    const uint16_t ch = CH_MAIN, id = ID_OUT2_MODE;
    int v = 0;
    get_setting(SETTINGS, &ch, &id, &v);
    return v == 0;                                /* OUT 2 Mode: 0 Mono, 1 Stereo */
}

/* A button's "off" (its vtable +0x2c: 1 hides it), as the page's setup turns OUT3 off in Stereo. */
static void button_off(uint8_t *b, int off)
{
    void (*set)(uint8_t *, int) = *(void (**)(uint8_t *, int))(*(uint8_t **)b + 0x2c);
    set(b, off);
}

/* The OUT3 buttons: "USB" while USB is selected or OUT 2 Mode is Stereo (then shown: the page hid
 * them), else "OUT3". */
static void usb_button(uint8_t *page, int usb, int sends)
{
    uint8_t *b = page + PAGE_BUTTONS + SEND_OUT3 * BUTTON_SIZE;
    int stereo = !out2_mono();
    for (unsigned row = 1; row < 3; row++) {
        button_label(b + row * ROW_SIZE, usb || stereo ? "USB" : "OUT3");
        if (stereo)
            button_off(b + row * ROW_SIZE, 0);
    }
    if (usb && sends)
        for (unsigned row = 0; row < 3; row++)
            button_lit(b + row * ROW_SIZE, 1);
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

/* At 0x0812eddc, the page's setup reselecting what was selected (and from rt_select_button). */
void rt_select(uint8_t *page, unsigned index)
{
    int sends = *(uint32_t *)(page + PAGE_MODE) != 0;
    if (sends && index == SEND_CUEB && !cue_mono())
        index = SEND_CUE;
    if (sends && index == SEND_OUT3 && !out2_mono())
        index = SEND_USB;
    mixer_select(page, index);
    if (sends)
        cue_button(page, index == SEND_CUEB);
    usb_button(page, sends && index == SEND_USB, sends);
}

/* At 0x0812ec10, a button press (index 0-5). CUE pressed while CUE is shown, in Mono: CUE B. */
void rt_select_button(uint8_t *page, unsigned index)
{
    if (*(uint32_t *)(page + PAGE_MODE) != 0 && index == SEND_CUE
        && *(uint32_t *)(page + PAGE_SENDS_INDEX) == SEND_CUE && cue_mono())
        index = SEND_CUEB;
    if (*(uint32_t *)(page + PAGE_MODE) != 0 && index == SEND_OUT3
        && *(uint32_t *)(page + PAGE_SENDS_INDEX) == SEND_OUT3)
        index = SEND_USB;                         /* (in Stereo rt_select makes any OUT3 USB) */
    rt_select(page, index);
}

/* A MIXER fader's little arrows: one per send, set from the settings in the strip refresh (0x0812e520):
 * 0 FX1, 1 FX2, 2 CUE, 3 OUT2, 4 OUT3, 5 PAN; the selected send's arrow is shown (0x08141ad2). Slot 6
 * is unused on stock: it becomes CUE2's. */
#define ARROW_CUEB 6u

#define ARROW_OUT3 4u
#define ARROW_NONE 7u                 /* shows none */

static void arrow_from(uint8_t *fader, unsigned arrow, uint16_t ch, uint16_t id, int shown)
{
    int v = 0;
    get_setting(SETTINGS, &ch, &id, &v);
    arrow_range(fader, arrow, -60.f, 0.f);
    arrow_set(fader, arrow, (float)v / 1000.f * 60.f - 60.f, shown);
}

/* In the strip refresh, right after the loop that sets arrows 0-4, in place of "mov.w sb, #0": sets
 * arrow 6 from the track's CUE2 (as the loop does, value / 1000 * 60 - 60), shown only in Mono; and
 * in OUT 2 Mode Stereo, where OUT3 isn't used, OUT3's arrow 4 from the track's USB send. */
void rt_arrow_cueb(uint8_t *fader, const int16_t *ch)
{
    arrow_from(fader, ARROW_CUEB, (uint16_t)*ch, ID_CUEB, cue_mono());
    if (!out2_mono())
        arrow_from(fader, ARROW_OUT3, (uint16_t)*ch, ID_USB, 1);
}

/* The arrow a fader shows for one of our sends: CUE2 6; USB 4 in Stereo, none in Mono. */
void rt_fader_arrow(uint8_t *strip, unsigned id)
{
    if (id == ID_CUEB)
        strip_arrow(strip, ARROW_CUEB);
    else if (id == ID_USB)
        strip_arrow(strip, out2_mono() ? ARROW_NONE : ARROW_OUT3);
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

/* At 0x0812e6d8, in place of "bhs.w 0x812ddfc" (a fader's send id >= 0x174: no arrow): with CUE2 or
 * USB selected, the arrow rt_fader_arrow picks. r3 is the id, r6 the strip; 0x0812e534 is the
 * function's return, which restores everything from the stack (lr isn't used). */
__attribute__((naked)) void rt_fader_hook(void)
{
    __asm volatile(
        "mov r0, r6\n"
        "mov r1, r3\n"
        "bl rt_fader_arrow\n"
        "ldr r3, =0x0812e535\n"
        "bx r3\n"
        ".ltorg\n");
}

static uint8_t *track_cue_knob(void)
{
    uint8_t *root = UI_ROOT;
    return root ? root + TRACK_PAGE + TRACK_CUE_KNOB : 0;
}

static uint8_t *track_out3_knob(void)
{
    uint8_t *root = UI_ROOT;
    return root ? root + TRACK_PAGE + TRACK_OUT3_KNOB : 0;
}

/* The id the TRACK page's OUT3 knob shows: USB in OUT 2 Mode Stereo; in Mono, USB if it shows it now,
 * else OUT3. */
unsigned rt_track_out3_id(void)
{
    uint8_t *k = track_out3_knob();
    if (!out2_mono() || (k && *(uint16_t *)(k + KNOB_ID) == ID_USB))
        return ID_USB;
    return ID_OUT3;
}

/* The id the TRACK page's CUE knob shows: CUE2 if it shows it now and CUE Mode is Mono, else CUE. */
unsigned rt_track_cue_id(void)
{
    uint8_t *k = track_cue_knob();
    if (k && *(uint16_t *)(k + KNOB_ID) == ID_CUEB && cue_mono())
        return ID_CUEB;
    return ID_CUE;
}

/* The knob widgets' event handler (their vtable, 0x0814b66c): as before, then a second tap (event
 * 0x169) on the TRACK page's CUE knob in Mono, once the encoders are already on the sends row, flips
 * it between CUE and CUE2. The first tap only moves the encoders, as on stock. */
int rt_knob_event(uint8_t *knob, const uint16_t *ev)
{
    uint8_t *cue = track_cue_knob(), *out3 = track_out3_knob();
    int again = ev[0] == EV_TAP && cue && (knob == cue || knob == out3) &&
                *(uint32_t *)(cue - TRACK_CUE_KNOB + TRACK_BANK) == BANK_SENDS;
    int r = knob_event(knob, ev);
    if (!again)
        return r;
    uint16_t id = *(uint16_t *)(knob + KNOB_ID);
    if (knob == cue && cue_mono())
        id = id == ID_CUEB ? ID_CUE : ID_CUEB;
    else if (knob == out3 && out2_mono())
        id = id == ID_USB ? ID_OUT3 : ID_USB;
    else
        return r;
    uint16_t ch = *(uint16_t *)(knob + KNOB_CHANNEL);
    int v = 0;
    get_setting(SETTINGS, &ch, &id, &v);
    knob_show(knob, id, v, 1);
    return r;
}

/* In the TRACK page's refresh (0x08133038), in place of the three "movw rN, #0x15d" for the CUE knob:
 * the id it shows, in the same register, every other register kept. */
#define TRACK_ID_HOOK(name, fn, reg, saved)             \
    __attribute__((naked)) void name(void)              \
    {                                                   \
        __asm volatile(                                 \
            "push {" saved ", r12, lr}\n"               \
            "bl " #fn "\n"                              \
            "mov " #reg ", r0\n"                        \
            "pop {" saved ", r12, lr}\n"                \
            "bx lr\n");                                 \
    }
TRACK_ID_HOOK(rt_track_id_r3, rt_track_cue_id, r3, "r0, r1, r2, r4")
TRACK_ID_HOOK(rt_track_id_r1, rt_track_cue_id, r1, "r0, r2, r3, r4")
TRACK_ID_HOOK(rt_track_id_r2, rt_track_cue_id, r2, "r0, r1, r3, r4")
/* The same for the OUT3 knob's three "movw rN, #0x15f". */
TRACK_ID_HOOK(rt_track_out3_r3, rt_track_out3_id, r3, "r0, r1, r2, r4")
TRACK_ID_HOOK(rt_track_out3_r1, rt_track_out3_id, r1, "r0, r2, r3, r4")
TRACK_ID_HOOK(rt_track_out3_r2, rt_track_out3_id, r2, "r0, r1, r3, r4")

/* Meters: the screens draw a track's meter in mono or stereo from its Source (mono for In L / In R).
 * The USB In track plays the USB return in stereo whatever its Source says, so its meter is stereo. */
unsigned rt_meter_mono(unsigned mono, unsigned track)
{
    const uint16_t ch = CH_MAIN, id = ID_USB_IN;
    int v = 0;
    if (!mono)
        return 0;
    get_setting(SETTINGS, &ch, &id, &v);
    return v > 0 && (unsigned)v == track + 1 ? 0u : mono;
}

/* MIXER page, at 0x0812cea0, in place of "bl 0x0812db82" (r0 the strip, r1 mono, r4 -> the track). */
__attribute__((naked)) void rt_meter_mixer_hook(void)
{
    __asm volatile(
        "push {r0, lr}\n"
        "mov r0, r1\n"
        "ldrh r1, [r4]\n"
        "bl rt_meter_mono\n"
        "mov r1, r0\n"
        "pop {r0, lr}\n"
        "ldr r12, =0x0812db83\n"
        "bx r12\n"
        ".ltorg\n");
}

/* TRACK page, at 0x08133696, in place of "bl 0x08141c2e" (r0 the meter, r1 mono, r4 the page, whose
 * +0xbc9c is the track). */
__attribute__((naked)) void rt_meter_track_hook(void)
{
    __asm volatile(
        "push {r0, lr}\n"
        "mov r0, r1\n"
        "add r1, r4, #0xbc00\n"
        "ldrh r1, [r1, #0x9c]\n"
        "bl rt_meter_mono\n"
        "mov r1, r0\n"
        "pop {r0, lr}\n"
        "ldr r12, =0x08141c2f\n"
        "bx r12\n"
        ".ltorg\n");
}

/* USB In's list shows only the project's tracks: OFF, 1 to Chan Count (0x113, MAIN, 6-12). The screens
 * ask the definitions table for a list's length (0x08136768) and its last value (0x081367c8); both are
 * replaced by these, which answer for USB In from Chan Count and otherwise as the originals. */
#define ID_CHAN_COUNT 0x113u
#define DEFS (*(uint8_t *volatile *)0x3001eef8u)
#define DEF_LAST 0x20bu

static int chan_count(void)
{
    const uint16_t ch = CH_MAIN, id = ID_CHAN_COUNT;
    int v = 0;
    get_setting(SETTINGS, &ch, &id, &v);
    return v >= 1 && v <= 12 ? v : 12;
}

static uint8_t *def_rec(unsigned id)
{
    uint8_t *t = DEFS;
    if (!t || id > DEF_LAST)
        return 0;
    uint8_t *r = t + id * 0x1c;
    return *(uint16_t *)r ? r : 0;
}

int rt_def_count(unsigned id)
{
    uint8_t *r = def_rec(id);
    if (!r)
        return 0;
    if (id == ID_USB_IN)
        return chan_count() + 1;
    return *(int *)(r + 0xc);
}

int rt_def_max(unsigned id)
{
    uint8_t *r = def_rec(id);
    if (!r)
        return 0;
    if (id == ID_USB_IN)
        return chan_count();
    return (uint8_t)(r[2] - 5) <= 1 ? *(int *)(r + 0xc) - 1 : *(int *)(r + 0x14);
}

/* Recording: at arm/start (0x08124f94) the firmware reads each rec-enabled track's Source and makes no
 * file for Source None; otherwise it makes the file mono for In L / In R, stereo for In. The USB In
 * track plays the USB return in stereo whatever its Source, so it records as if its Source were a
 * stereo input (the audio core records the track itself, not the port). */
#define set_value FW(int (*)(void *, unsigned), 0x08120848u)
#define ID_SOURCE 0x112u
int rt_rec_source(void *set, unsigned id)
{
    int v = set_value(set, id);
    const uint16_t ch = CH_MAIN, uid = ID_USB_IN;
    int usb = 0;
    unsigned off = (unsigned)set - ((unsigned)SETTINGS + 0xc08u);
    if (id != ID_SOURCE || off >= 12u * 0x30u || off % 0x30u)
        return v;
    get_setting(SETTINGS, &ch, &uid, &usb);
    return usb > 0 && (unsigned)usb == off / 0x30u + 1u ? 1 : v;
}
