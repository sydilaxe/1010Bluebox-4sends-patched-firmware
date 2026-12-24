/* Routing add-on, audio core (M7): split cue and the USB send bus.
 *
 * CUE Mode Mono (parameter 0x1da, on MAIN: target 0x0c, or global 0x18) makes the PHONES jack two
 * mono sends, the way OUT 2 Mode Mono splits OUT2 and OUT3: left = the CUE bus summed to mono, right =
 * a new per-track CUE B send (parameter 0x1d9, targets 0-11) summed to mono. Both go through the PHONES
 * level. The screens (src/rt_m4.c) send both the way they send every other setting.
 * CUE Mode Stereo (the default) and Phones Src = MAIN leave the phones exactly as stock.
 *
 * The USB send: USB Send (0x203) gets a fourth choice, 3, a stereo USB bus that every track feeds
 * with its own USB send (0x1db, targets 0-11, the same units as CUE), from its input (Pre Fader) or
 * its post-fader bus (Post Fader), as USB Bus (0x1dc, on MAIN) says for all tracks. rt_usb_hook copies
 * it to the computer in place of the stock pair. USB stays 2 channels.
 *
 * USB MIDI (0x1de, one of the bluebox's own settings, TOOLS: global) OFF takes the bluebox's MIDI port off
 * USB: the computer sees an audio interface only. USB audio and the MIDI jacks are as before.
 *
 * Hooks (docs/routing.md has the addresses and what each replaces):
 * - rt_mix_hook: in the mixer's process, after the channel-strip loop. Reads this block's events,
 *   then adds every strip into the CUE B bus with its own pre- and post-fader send records, which
 *   follow the strip's stock CUE sends' pre/post switch.
 * - rt_out: the output node's process (its vtable entry), to know where the node is: its phones
 *   level stage and its Phones Src = MAIN flag.
 * - rt_phones_hook: where the final stage copies the phones bus's right channel to the codec buffer.
 *   Builds both mono channels there.
 *
 * Firmware routines are called at their addresses; the structures are the firmware's own
 * (docs/routing.md). Nothing here allocates: the state lives at RT_STATE, RAM no firmware code uses.
 */
#include <stdint.h>

#define RT_STATE 0x2404C400u
#define RT_MAGIC 0x32545235u          /* "5RT2": bump when the state's layout changes (RAM outlives a reset) */
#define ID_CUEB 0x1d9u                /* per track, targets 0-11, the same units as CUE (0x15d) */
#define ID_USB 0x1dbu                 /* per track, targets 0-11: the USB bus send, the same units */
#define ID_USB_TYPE 0x1dcu            /* MAIN (target 0x0c) or global: 0 Pre Fader, 1 Post Fader */
#define USB_SEND_BUS 3u
#define ID_USB_IN 0x1ddu              /* MAIN (target 0x0c) or global: 0 OFF, 1-12 the track that hears USB */
#define USB_PORT 6u                   /* the input port number the USB return poses as (stock: 0-5) */
#define SRC_STEREO 3u                 /* a track's source kind: 1 left, 2 right, 3 stereo */               /* USB Send (0x203): 0 MAIN, 1 CUE, 2 OUT2; 3 the USB bus */
#define ID_CUE_MODE 0x1dau            /* MAIN (target 0x0c) or global (0x18): 0 Stereo, 1 Mono */
#define ID_USB_MIDI 0x1deu            /* global: 0 OFF, 1 ON */
#define ID_USB_RCV 0x204u             /* the last setting a project load sends, on MAIN */
#define T_MAIN 0x0cu
#define T_GLOBAL 0x18u
#define EV_PARAM 0x39u
#define EV_LOAD 0x7bu                 /* global: the screens start loading a project */
#define TRACKS 12
#define MAXF 64                       /* frames a block; the engine runs 32 */
#define PORT_PHONES 0x0fu

/* A send: +0 on, +4 level (linear), +8 value as set, +0xc idle, +0x10 gain now, +0x14 target. */
struct send {uint8_t on, pad[3]; float level, value; uint8_t idle, pad2[3]; float gain, target;};
/* A bus: +0 capacity, +4 frames (0: capacity), +8/+0xc left/right, +0x10 silent, +0x11 written. */
struct bus {uint32_t cap, frames; float *l, *r; uint8_t silent, written, pad[2];};
struct event {uint8_t type, pad[7]; uint32_t target; uint16_t id, pad2; int32_t value; uint32_t pad3;};
/* An output level stage: +0xc idle (silent), +0x10 gain now, +0x14 target. */
struct level {uint8_t pad[0xc]; uint8_t idle, pad2[3]; float gain, target;};

struct rt_state {
    uint32_t magic;
    uint32_t cue_mode;            /* 1: Mono */
    uint8_t *out;                 /* the output node */
    uint32_t fresh;               /* the CUE B bus holds a block the phones haven't used */
    struct bus cueb;
    uint32_t pad;
    struct send pre[TRACKS], post[TRACKS];
    float bl[MAXF], br[MAXF];
    uint32_t usb_on;              /* USB Send is the USB bus */
    uint32_t usb_fresh;           /* the USB bus holds a block USB hasn't used */
    struct bus usbb;
    uint32_t usb_pre;             /* the USB sends take the input bus, not the post-fader one */
    struct send usb[TRACKS];      /* always on */
    float ul[MAXF], ur[MAXF];
    /* the USB return as a track's input */
    uint32_t usb_track;           /* USB In: 0 OFF, else track + 1 */
    uint8_t *in_node;             /* the input node */
    uint32_t in_forced, in_port, in_kind;     /* track + 1 whose input record is ours; its own */
    uint32_t mix_forced, mix_kind;            /* track + 1 whose mixer strip source is ours; its own */
    uint32_t rcv_on;              /* this block, USB playback goes to usbin */
    uint32_t in_fresh;            /* usbin holds this block's USB playback */
    struct bus usbin;
    uint32_t pad4;
    float il[MAXF], ir[MAXF];
    /* the USB clock loop */
    uint32_t fb_hold;             /* this 1.6 s window, playback ran short: don't integrate it */
    /* USB MIDI: MIDI_OFF, or anything else for on (so the USB interrupt can read midi_off before the
     * state is set up) */
    uint32_t midi_want;           /* as set */
    uint32_t midi_off;            /* as USB has it now */
    uint32_t param_at;            /* ms tick of the last setting from the screens */
    uint32_t loading, load_at;    /* a project is loading, since */
    /* USB in step, kept by the USB interrupt (rt_out_packet, rt_in_packet, rt_clock) */
    int32_t owed;                 /* frames playback took that recording hasn't sent yet */
    uint32_t outs, ins;           /* playback packets since the last recording one, and the reverse */
    int32_t both;                 /* what both rings hold together, smoothed, frames * 256 */
    uint32_t steer;               /* recording packets since the last look at it */
    int32_t clk, clk_odd;         /* the clock measurement last used, and one set aside */
};
_Static_assert(sizeof(struct send) == 0x18, "send record");
_Static_assert(sizeof(struct bus) == 0x14, "bus");
_Static_assert(sizeof(struct event) == 0x18, "event");
_Static_assert(sizeof(struct rt_state) <= 0xc00, "state fits its RAM");

#define FW(type, addr) ((type)((addr) | 1u))
#define bus_at      FW(struct bus *(*)(void *, unsigned), 0x080534f4u)
#define queue_of    FW(void *(*)(void *, unsigned), 0x080534acu)
#define queue_next  FW(int (*)(void *, unsigned, struct event *), 0x0804e348u)
#define send_add    FW(void (*)(struct send *, struct bus *, struct bus *), 0x0805236cu)
#define send_set    FW(void (*)(struct send *, float), 0x080522f0u)
#define send_curve  FW(float (*)(float), 0x08056998u)
#define bus_reset   FW(void (*)(struct bus *), 0x0804cec4u)
#define bus_size    FW(void (*)(struct bus *, unsigned), 0x0804ceb8u)
#define bus_frames  FW(unsigned (*)(struct bus *), 0x0804ced0u)
#define fcopy       FW(void (*)(const float *, unsigned, float *), 0x08055dc4u)
#define out_process FW(unsigned (*)(uint8_t *, void *), 0x0804e3acu)
#define in_process  FW(unsigned (*)(uint8_t *, void *), 0x0804d368u)
#define in_bus      FW(struct bus *(*)(void *, unsigned), 0x08053508u)
#define ring_fill   FW(int (*)(const void *), 0x08066750u)

#define ms_tick     FW(uint32_t (*)(void), 0x0805e1acu)
#define usb_reconnect FW(void (*)(unsigned), 0x08065548u)
#define midi_init   FW(int (*)(void *), 0x08066f40u)
#define usb_configured FW(void (*)(void), 0x08065494u)

#define USB_STARTED (*(volatile uint32_t *)0x24009224u) /* the USB device runs */
#define USB_MODE    (*(volatile uint32_t *)0x2400921cu) /* 1: audio (and MIDI) */
#define MIDI_TX_BUSY (*(volatile uint32_t *)0x24009cf0u)
#define CONFIG_DESC ((uint8_t *)0x240000acu)    /* the configuration descriptor, in RAM */
#define CONFIG_LEN  291u              /* whole: 5 interfaces */
#define CONFIG_AUDIO_LEN 191u         /* up to the MIDI function (its IAD, interfaces 3 and 4) */
#define MIDI_OFF    0x46464f4du       /* "MOFF" */
#define MIDI_QUIET  500u              /* ms without a setting before USB restarts */
#define MIDI_LOAD   10000u            /* ms a project load is waited for */

#define PB_RING     (*(void *volatile *)0x240001dcu)  /* the USB playback ring */
#define PB_SILENT   (*(volatile uint32_t *)0x24009588u) /* engine blocks played silent, this window */
#define PB_SHORT    48                /* frames: one USB packet */
struct rt_state;
static void fb_watch(struct rt_state *s);

#define IN_COUNT 0x1a0u               /* input node: tracks */
#define IN_REC0 0x20u                 /* records of 0x20: +0 port (0-5), +4 kind (0 none, 1 L, 2 R, 3 stereo) */
#define IN_REC_SIZE 0x20u

#define MIX_STRIPS 0xe68u             /* mixer: strip count */
#define MIX_STRIP0 0x20u
#define STRIP_SIZE 0x130u
#define STRIP_POST 0x14u              /* strip: its post-fader bus */
#define STRIP_CUE_PRE 0xa0u           /* strip: stock CUE sends */
#define STRIP_CUE_POST 0xb8u
#define OUT_PHONES_LEVEL 0x8cu        /* output node: phones level stage */
#define OUT_PHONES_MAIN 0x88u         /* output node: Phones Src = MAIN */

static struct rt_state *state(void)
{
    struct rt_state *s = (struct rt_state *)RT_STATE;
    if (s->magic != RT_MAGIC) {
        uint32_t *w = (uint32_t *)s;
        for (unsigned i = 0; i < sizeof *s / 4; i++)
            w[i] = 0;
        float off = send_curve(0.f);  /* CUE B at 0, as a value the screens can show */
        for (unsigned i = 0; i < TRACKS; i++) {
            s->pre[i].idle = s->post[i].idle = 1;
            s->pre[i].value = s->post[i].value = off;
            s->usb[i].on = 1;
            s->usb[i].value = off;
        }
        s->usbb.cap = MAXF;
        s->usbb.l = s->ul;
        s->usbb.r = s->ur;
        s->usbb.silent = 1;
        s->usbin.cap = MAXF;
        s->usbin.l = s->il;
        s->usbin.r = s->ir;
        s->usbin.silent = 1;
        s->cueb.cap = MAXF;
        s->cueb.l = s->bl;
        s->cueb.r = s->br;
        s->cueb.silent = 1;
        s->magic = RT_MAGIC;
    }
    return s;
}

/* The stock CUE send's pre/post switch, copied to ours: on, its target is our level; off, 0. */
static void follow(struct send *ours, const struct send *stock)
{
    if (ours->on != stock->on) {
        ours->on = stock->on;
        ours->target = ours->on ? ours->level : 0.f;
        ours->idle = 0;
    }
}

void rt_event(struct rt_state *s, const struct event *e)
{
    if (e->type != EV_PARAM)
        return;
    if (e->id == ID_CUEB && e->target < TRACKS) {
        /* as the mixer sets CUE (0x15d): value / 1000 through the send curve, both records */
        float v = send_curve((float)e->value * 0.001f);
        send_set(&s->pre[e->target], v);
        send_set(&s->post[e->target], v);
    } else if (e->id == ID_USB && e->target < TRACKS) {
        send_set(&s->usb[e->target], send_curve((float)e->value * 0.001f));
        s->usb[e->target].idle = 0;
    } else if (e->id == ID_USB_TYPE && (e->target == T_MAIN || e->target == T_GLOBAL)) {
        s->usb_pre = e->value == 0;
    } else if (e->id == ID_USB_IN && (e->target == T_MAIN || e->target == T_GLOBAL)) {
        s->usb_track = e->value >= 0 && e->value <= TRACKS ? (uint32_t)e->value : 0;
    } else if (e->id == ID_CUE_MODE && (e->target == T_MAIN || e->target == T_GLOBAL)) {
        s->cue_mode = e->value != 0;
    }
}

void rt_mix(uint8_t *mixer, void *ctx)
{
    struct rt_state *s = state();
    struct event e;
    void *q = queue_of(ctx, *(uint32_t *)(mixer + 0x18));
    for (unsigned i = 0; queue_next(q, i, &e); i++)
        rt_event(s, &e);
    q = queue_of(ctx, T_GLOBAL);
    for (unsigned i = 0; queue_next(q, i, &e); i++)
        rt_event(s, &e);

    s->in_fresh = 0;                  /* this block's USB return is used up (rt_rcv_port runs first) */
    fb_watch(s);
    /* USB In: the chosen track's strip takes a stereo source, whatever its own Source says */
    if (s->mix_forced && s->mix_forced != s->usb_track) {
        mixer[MIX_STRIP0 + (s->mix_forced - 1) * STRIP_SIZE + 6] = (uint8_t)s->mix_kind;
        s->mix_forced = 0;
    }
    if (s->usb_track && (int)s->usb_track <= *(int *)(mixer + MIX_STRIPS)) {
        uint8_t *kind = mixer + MIX_STRIP0 + (s->usb_track - 1) * STRIP_SIZE + 6;
        if (s->mix_forced != s->usb_track) {
            s->mix_kind = *kind;
            s->mix_forced = s->usb_track;
        }
        *kind = SRC_STEREO;
    }

    unsigned n = bus_frames(bus_at(ctx, PORT_PHONES));
    if (n > MAXF)
        n = MAXF;
    bus_reset(&s->cueb);
    bus_size(&s->cueb, n);
    s->fresh = 1;
    bus_reset(&s->usbb);
    bus_size(&s->usbb, n);
    s->usb_fresh = 1;
    if (!s->cue_mode && !s->usb_on)
        return;
    int count = *(int *)(mixer + MIX_STRIPS);
    if (count > TRACKS)
        count = TRACKS;
    for (int i = 0; i < count; i++) {
        uint8_t *strip = mixer + MIX_STRIP0 + (unsigned)i * STRIP_SIZE;
        if (!strip[6] && !strip[0xa])      /* no input selected: the mixer skips the strip too */
            continue;
        if (s->cue_mode) {
            follow(&s->pre[i], (const struct send *)(strip + STRIP_CUE_PRE));
            follow(&s->post[i], (const struct send *)(strip + STRIP_CUE_POST));
            send_add(&s->pre[i], bus_at(ctx, (unsigned)i), &s->cueb);
            send_add(&s->post[i], (struct bus *)(strip + STRIP_POST), &s->cueb);
        }
        if (s->usb_on)
            send_add(&s->usb[i], s->usb_pre ? bus_at(ctx, (unsigned)i) : (struct bus *)(strip + STRIP_POST),
                     &s->usbb);
    }
}

/* Where the audio object picks what USB Send copies to the computer (obj = the audio object +
 * 0x1000, n frames, out = its buffer table: +0x54 / +0x58 the USB capture's left / right). Returns
 * USB Send for the stock code to go on with, or -1 when it was the USB bus and this did the copy. */
int rt_usb(const uint8_t *obj, unsigned n, float *const *out)
{
    struct rt_state *s = state();
    uint32_t src = *(const uint32_t *)(obj + 0x500);
    s->usb_on = src == USB_SEND_BUS;
    if (!s->usb_on)
        return (int)src;
    float *l = out[0x54 / 4], *r = out[0x58 / 4];
    int have = s->usb_fresh && !s->usbb.silent && n <= MAXF && n <= bus_frames(&s->usbb);
    for (unsigned k = 0; k < n; k++) {
        l[k] = have ? s->ul[k] : 0.f;
        r[k] = have ? s->ur[k] : 0.f;
    }
    s->usb_fresh = 0;
    return -1;
}

/* At 0x0804c5b6, in place of "ldr.w r3, [r6, #0x500]" (USB Send): r6 is the audio object + 0x1000,
 * r7 the frames, r4 the buffer table. r3 = USB Send as before, or, for the USB bus, on at 0x0804c5de
 * past the stock copy. */
__attribute__((naked)) void rt_usb_hook(void)
{
    __asm volatile(
        "push {r0, r1, r2, r3, r12, lr}\n"
        "mov r0, r6\n"
        "mov r1, r7\n"
        "mov r2, r4\n"
        "bl rt_usb\n"
        "str r0, [sp, #12]\n"
        "pop {r0, r1, r2, r3, r12, lr}\n"
        "cmn r3, #1\n"
        "bne 1f\n"
        "ldr lr, =0x0804c5df\n"
        "1:\n"
        "bx lr\n"
        ".ltorg\n");
}

/* The input node's process (its vtable entry): USB In makes the chosen track's input record read port
 * USB_PORT in stereo (its own record kept, and put back when USB In moves), then the official process. */
unsigned rt_in(uint8_t *node, void *ctx)
{
    struct rt_state *s = state();
    s->in_node = node;
    int count = *(int *)(node + IN_COUNT);
    if (s->in_forced && s->in_forced != s->usb_track) {
        uint8_t *r = node + IN_REC0 + (s->in_forced - 1) * IN_REC_SIZE;
        *(uint32_t *)r = s->in_port;
        r[4] = (uint8_t)s->in_kind;
        s->in_forced = 0;
    }
    if (s->usb_track && (int)s->usb_track <= count) {
        uint8_t *r = node + IN_REC0 + (s->usb_track - 1) * IN_REC_SIZE;
        if (s->in_forced != s->usb_track || *(uint32_t *)r != USB_PORT || r[4] != SRC_STEREO) {
            s->in_port = *(uint32_t *)r;        /* its own (again, if its Source changed meanwhile) */
            s->in_kind = r[4];
            s->in_forced = s->usb_track;
        }
        *(uint32_t *)r = USB_PORT;
        r[4] = SRC_STEREO;
    }
    return in_process(node, ctx);
}

/* In the input node's copy loop, in place of "bl 0x08053508" (an input port's bus): USB_PORT is ours. */
struct bus *rt_in_port(void *ctx, unsigned port)
{
    if (port != USB_PORT)
        return in_bus(ctx, port);
    struct rt_state *s = state();
    s->usbin.silent = !s->in_fresh;
    s->usbin.written = 1;              /* +0x11: stereo */
    return &s->usbin;
}

/* USB Rcv (0x0804c808), where it reads its switch (r7 = the audio object + 0x1000): with USB In on,
 * on, whatever USB Rcv says. */
unsigned rt_rcv_on(const uint8_t *obj)
{
    struct rt_state *s = state();
    s->rcv_on = s->in_forced != 0;
    return s->rcv_on ? 1u : obj[0x4f7];
}

/* ... where it reads its port: with USB In on, port 0, but with port 0's two channel buffers (in the
 * routine's own copy of the table, at its sp + 8 / + 0xc) swapped for usbin's, cleared first: the
 * routine may write nothing (no USB playback), which then reads as silence. */
unsigned rt_rcv_port(const uint8_t *obj, unsigned n, float **table)
{
    struct rt_state *s = state();
    if (!s->rcv_on || n > MAXF)
        return *(const uint32_t *)(obj + 0x4fc);
    for (unsigned k = 0; k < MAXF; k++)
        s->il[k] = s->ir[k] = 0.f;
    table[0x8 / 4] = s->il;           /* port p: left at sp + 8 + 8p, right at sp + 0xc + 8p */
    table[0xc / 4] = s->ir;
    s->usbin.frames = n;
    s->in_fresh = 1;
    return 0;
}

/* At 0x0804c818, in place of "ldrb.w r4, [r7, #0x4f7]". */
__attribute__((naked)) void rt_rcv_on_hook(void)
{
    __asm volatile(
        "push {r0, r1, r2, r3, r12, lr}\n"
        "mov r0, r7\n"
        "bl rt_rcv_on\n"
        "mov r4, r0\n"
        "pop {r0, r1, r2, r3, r12, lr}\n"
        "bx lr\n");
}

/* At 0x0804c84a, in place of "ldrh.w r4, [r7, #0x4f8]" (which channels): with USB In on, both. */
__attribute__((naked)) void rt_rcv_mask_hook(void)
{
    __asm volatile(
        "ldrh.w r4, [r7, #0x4f8]\n"
        "push {r0}\n"
        "ldr r0, =%[rcv_on]\n"
        "ldr r0, [r0]\n"
        "cmp r0, #0\n"
        "it ne\n"
        "movne r4, #3\n"
        "pop {r0}\n"
        "bx lr\n"
        ".ltorg\n"
        :
        : [rcv_on] "i"(RT_STATE + __builtin_offsetof(struct rt_state, rcv_on)));
}

/* At 0x0804c854, in place of "ldr.w r8, [r7, #0x4fc]" (r6 = frames, the routine's sp = ours + 24). */
__attribute__((naked)) void rt_rcv_port_hook(void)
{
    __asm volatile(
        "push {r0, r1, r2, r3, r12, lr}\n"
        "mov r0, r7\n"
        "mov r1, r6\n"
        "add r2, sp, #24\n"
        "bl rt_rcv_port\n"
        "mov r8, r0\n"
        "pop {r0, r1, r2, r3, r12, lr}\n"
        "bx lr\n");
}

unsigned rt_out(uint8_t *node, void *ctx)
{
    state()->out = node;
    return out_process(node, ctx);
}

/* In place of the final stage's copy of the phones bus's right channel (r0 source, r1 frames,
 * r2 the codec's right buffer; out = the stage's buffer table, whose first word is the left). */
void rt_phones(const float *src, unsigned n, float *dst, float *const *out)
{
    fcopy(src, n, dst);
    struct rt_state *s = state();
    if (!s->cue_mode || !s->out || s->out[OUT_PHONES_MAIN])
        return;
    float *left = out[0];
    for (unsigned k = 0; k < n; k++)
        left[k] = 0.5f * (left[k] + src[k]);
    const struct level *lv = (const struct level *)(s->out + OUT_PHONES_LEVEL);
    float g = lv->idle ? 0.f : 0.5f * lv->gain;
    int have = s->fresh && !s->cueb.silent && n <= bus_frames(&s->cueb);
    for (unsigned k = 0; k < n; k++)
        dst[k] = have ? g * (s->bl[k] + s->br[k]) : 0.f;
    s->fresh = 0;
}

/* Every event from the screens core, as the engine's loop hands it to the router (0x08051c4c), before
 * it is queued. A node's queue holds 64 events and drops the rest silently: loading a project sends
 * far more than that in one go, so the queue alone can lose ours (USB In stayed OFF after power-on). */
void rt_route(const struct event *e)
{
    struct rt_state *s = state();
    rt_event(s, e);
    if (e->type == EV_LOAD && e->target == T_GLOBAL) {
        s->loading = 1;
        s->load_at = ms_tick();
    } else if (e->type == EV_PARAM) {
        s->param_at = ms_tick();
        if (e->id == ID_USB_MIDI && e->target == T_GLOBAL)
            s->midi_want = e->value ? 0 : MIDI_OFF;
        else if (e->id == ID_USB_RCV && e->target == T_MAIN)
            s->loading = 0;
    }
}

/* Restarts USB as the firmware's own reconnect does (0x08065548, new in 1.5.5): enters it at 0x0806563a,
 * past its tests, with the registers and stack it has there. It stops the class and the device, drops
 * off the bus for 50 ms, feeding the watchdog, and starts again: the computer reads the descriptors
 * anew. now: the ms tick. */
__attribute__((naked, noinline)) static void usb_restart(uint32_t now __attribute__((unused)))
{
    __asm volatile(
        "push {r4, r5, r6, r7, lr}\n"
        "sub sp, #0x14\n"
        "mov r3, r0\n"
        "ldr r4, =0x24009224\n"
        "ldr r5, =0x2400921c\n"
        "ldr r2, =0x24009218\n"
        "ldr r7, [r2]\n"
        "ldr r2, =0x24009208\n"
        "ldr r1, =0x0806563b\n"
        "bx r1\n"
        ".ltorg\n");
}

/* In the engine's loop, in place of its call to the firmware's reconnect check (idle: the transport is
 * stopped). A changed USB MIDI setting restarts USB, which holds the engine up for tens of ms: only
 * while stopped, and only once the screens have been quiet for a while and no project is loading. The
 * screens' queue holds 256 events and overwrites the oldest, and a load sends more in one go. */
void rt_usb_service(unsigned idle)
{
    struct rt_state *s = state();
    if (s->midi_want != s->midi_off && idle && USB_STARTED && USB_MODE == 1) {
        uint32_t now = ms_tick();
        if (now - s->param_at >= MIDI_QUIET && (!s->loading || now - s->load_at >= MIDI_LOAD)) {
            s->midi_off = s->midi_want;
            usb_restart(now);
            return;
        }
    }
    usb_reconnect(idle);
}

static int midi_is_off(void)
{
    return ((volatile struct rt_state *)RT_STATE)->midi_off == MIDI_OFF;
}

/* The class's configuration descriptor (its table, three speeds; the USB interrupt): without USB MIDI it
 * ends before the MIDI function, which is last in it. */
uint8_t *rt_config_desc(uint16_t *len)
{
    int off = midi_is_off();
    unsigned n = off ? CONFIG_AUDIO_LEN : CONFIG_LEN;
    CONFIG_DESC[2] = (uint8_t)n;
    CONFIG_DESC[3] = (uint8_t)(n >> 8);
    CONFIG_DESC[4] = off ? 3 : 5;
    *len = (uint16_t)n;
    return CONFIG_DESC;
}

/* At 0x080658ee, in the audio class's Init, in place of "bl 0x08066f40" (opens MIDI's endpoints, starts
 * receiving and marks USB configured): without USB MIDI, only the last. */
void rt_midi_init(void *dev)
{
    if (!midi_is_off()) {
        midi_init(dev);
        return;
    }
    MIDI_TX_BUSY = 0;
    usb_configured();
}

/* At 0x08067084, over the first two instructions of the routine that sends a MIDI message to USB (r0 the
 * message): without USB MIDI, 1, as when no computer is there; else on as before. */
__attribute__((naked)) void rt_midi_tx(void)
{
    __asm volatile(
        "ldr r1, =%[off_at]\n"
        "ldr r1, [r1]\n"
        "ldr r2, =%[off]\n"
        "cmp r1, r2\n"
        "bne 1f\n"
        "movs r0, #1\n"
        "bx lr\n"
        "1:\n"
        "push {r4, lr}\n"
        "sub sp, #0x10\n"
        "ldr r3, =0x08067089\n"
        "bx r3\n"
        ".ltorg\n"
        :
        : [off_at] "i"(RT_STATE + __builtin_offsetof(struct rt_state, midi_off)), [off] "i"(MIDI_OFF));
}

/* At 0x0804c4e0, in place of "bl 0x08051c4c" (r0 the graph, r1 the event): rt_route, then the router. */
__attribute__((naked)) void rt_route_hook(void)
{
    __asm volatile(
        "push {r0, r1, r2, r3, r12, lr}\n"
        "mov r0, r1\n"
        "bl rt_route\n"
        "pop {r0, r1, r2, r3, r12, lr}\n"
        "ldr r12, =0x08051c4d\n"
        "bx r12\n"
        ".ltorg\n");
}

/* The USB clock loop's integrator follows the bluebox's clock against the host's. When the host stops
 * sending for a while (a stall: tens of ms, packets lost), the ring runs short and the loop's error is
 * the lost packets, not the clocks: integrated, it winds the integrator up to its limit, and the ring
 * then overshoots and swings for 20 s and more after each stall. Each block, note a window in which the
 * ring ran short (under a packet) or the engine played silence; the window's end then leaves the
 * integrator as it was (rt_fb_integ_hook). The proportional term still refills the ring. */
static void fb_watch(struct rt_state *s)
{
    const void *ring = PB_RING;
    if (PB_SILENT || (ring && ring_fill(ring) < PB_SHORT))
        s->fb_hold = 1;
}

/* At 0x0806668a (the feedback window's end, in the USB interrupt), in place of the patch's
 * "bl 0x080dff54": r4 = the integrator's address, r3 = its value; less the step the next instruction
 * adds (r6 >> 3), so it stays as it was, when the ring's free space (r1, frames) is over 352 (the host
 * not sending, as 0x080dff54) or this window ran short. Then a new window starts. */
__attribute__((naked)) void rt_fb_integ_hook(void)
{
    __asm volatile(
        "push {r0, r1}\n"
        "movw r4, #0x9508\n"
        "movt r4, #0x2400\n"
        "ldr r3, [r4]\n"
        "ldr r0, =%[hold]\n"
        "ldr r1, [r0]\n"
        "cmp r1, #0\n"
        "mov.w r1, #0\n"
        "str r1, [r0]\n"
        "pop {r0, r1}\n"
        "bne 1f\n"
        "cmp r1, #352\n"
        "ble 2f\n"
        "1:\n"
        "sub.w r3, r3, r6, asr #3\n"
        "2:\n"
        "bx lr\n"
        ".ltorg\n"
        :
        : [hold] "i"(RT_STATE + __builtin_offsetof(struct rt_state, fb_hold)));
}

/* USB in step (0.6.2). The computer plays one frame for each it records, so what it holds ready to play
 * shrinks whenever the bluebox takes more than it sends. The official 1.5.2 answered a 49-frame playback
 * packet with a 49-frame recording packet (47 likewise); 1.5.5 steers recording by its own ring only, and
 * every correction of the playback clock came out of the computer's reserve. Here:
 * - rt_out_packet counts the frames playback took beyond 48 a packet, and rt_in_packet gives them back in
 *   the recording packets, a frame each;
 * - what one ring gains the other then loses, so the slow steering goes by both rings together;
 * - a playback ring that ran dry (the computer paused) is topped up with silence, not from the computer;
 * - a clock measurement far off (a lost USB frame interrupt reads as +30 Hz) counts only if it repeats.
 * All three run in the USB interrupt, and leave the official behaviour alone until the state exists. */
#define CAP_RING    (*(uint8_t *volatile *)0x240001e0u)
#define PACKET      48                /* frames */
#define FRAME       6                 /* bytes */
#define RATE_GONE   8u                /* packets one way with none the other: that stream isn't running */
#define RATE_OWED   96                /* the most kept to give back */
#define RATE_LO     ((248 - 24) * 256)     /* both rings together, frames * 256: 144 + 96, and half a block */
#define RATE_HI     ((248 + 24) * 256)
#define RATE_EVERY  16u               /* packets for each frame of steering, as the official one */
#define PB_DRY      32                /* frames: one engine block */
#define PB_REFILL   120               /* before the packet that ends the pause: 168 after it, 144 on average */
#define CLK_48K     98304             /* 48 kHz in the feedback's units, 0.488 Hz */
#define CLK_NEAR    31                /* 15 Hz: half of what one lost interrupt adds */

static int clampi(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }
static int near(int a, int b) { return a - b <= CLK_NEAR && b - a <= CLK_NEAR; }

/* A playback packet of len bytes, before it is copied into ring. Returns the ring's write index. */
uint32_t rt_out_packet(unsigned len, uint8_t *ring)
{
    struct rt_state *s = (struct rt_state *)RT_STATE;
    uint32_t w = *(uint32_t *)(ring + 0x10);
    if (s->magic != RT_MAGIC || !len)
        return w;
    s->ins = 0;
    if (s->outs < RATE_GONE) {
        s->outs++;
        int d = (int)len / FRAME - PACKET;
        if (d >= -1 && d <= 1)
            s->owed = clampi(s->owed + d, -RATE_OWED, RATE_OWED);
    } else {                          /* nobody is recording: nothing to give back later */
        s->owed = 0;
        s->both = 0;
    }
    int have = ring_fill(ring);
    if (have < PB_DRY) {
        uint8_t *buf = *(uint8_t **)ring;
        uint32_t size = *(uint32_t *)(ring + 4);
        for (int k = (PB_REFILL - have) * FRAME; k > 0; k--) {
            buf[w] = 0;
            if (++w == size)
                w = 0;
        }
        __asm volatile("dsb sy");
        *(uint32_t *)(ring + 0x10) = w;
    }
    return w;
}

/* A recording packet: official = the size (bytes) the 1.5.5 steering chose, have = the bytes in the ring.
 * Returns the size to send; the caller sends less if the ring holds less. */
unsigned rt_in_packet(unsigned official, unsigned have)
{
    struct rt_state *s = (struct rt_state *)RT_STATE;
    if (s->magic != RT_MAGIC)
        return official;
    s->outs = 0;
    const void *play = PB_RING;
    if (s->ins >= RATE_GONE || !play) {     /* nothing playing: the official steering */
        s->owed = 0;
        s->both = 0;
        return official;
    }
    s->ins++;
    int frames = (int)have / FRAME;
    int both = (ring_fill(play) + frames) * 256;
    s->both = s->both ? s->both + ((both - s->both) >> 6) : both;
    if (++s->steer >= RATE_EVERY) {
        s->steer = 0;
        s->owed += (s->both > RATE_HI) - (s->both < RATE_LO);
    }
    int n = PACKET + (s->owed > 0) - (s->owed < 0);
    int sent = n < frames ? n : frames;
    s->owed = clampi(s->owed - (sent - PACKET), -RATE_OWED, RATE_OWED);     /* a short packet is made up later */
    return (unsigned)n * FRAME;
}

/* The bluebox's rate against USB's, measured over a 1.6 s window, in the feedback's units: as measured if
 * it is near 48 kHz or the last one used, or if the window before said the same; else the last one used. */
int rt_clock(int now)
{
    struct rt_state *s = (struct rt_state *)RT_STATE;
    if (s->magic != RT_MAGIC)
        return now;
    if (near(now, CLK_48K) || near(now, s->clk) || near(now, s->clk_odd)) {
        s->clk = now;
        s->clk_odd = 0;
        return now;
    }
    s->clk_odd = now;
    return s->clk ? s->clk : CLK_48K;
}

/* At 0x0806618c, in place of "cmp.w r0, #0x120": r0 the packet's bytes, r5 the ring, ip its write index. */
__attribute__((naked)) void rt_out_hook(void)
{
    __asm volatile(
        "push {r0, r1, r4, lr}\n"
        "mov r1, r5\n"
        "bl rt_out_packet\n"
        "mov r12, r0\n"
        "pop {r0, r1, r4, lr}\n"
        "cmp.w r0, #0x120\n"
        "bx lr\n");
}

/* At 0x08065db2, in place of "cmp r3, r2; ldr r1, [r0]": r2 the size chosen, r3 the ring's bytes. */
__attribute__((naked)) void rt_in_hook(void)
{
    __asm volatile(
        "push {r0, r3, r12, lr}\n"
        "mov r0, r2\n"
        "mov r1, r3\n"
        "bl rt_in_packet\n"
        "mov r2, r0\n"
        "pop {r0, r3, r12, lr}\n"
        "ldr r1, [r0]\n"
        "cmp r3, r2\n"
        "bx lr\n");
}

/* At 0x080666b6, in place of "add.w r3, r3, r5, lsr #3": r5 >> 3 the rate measured. */
__attribute__((naked)) void rt_clock_hook(void)
{
    __asm volatile(
        "push {r1, r3, r4, lr}\n"
        "lsrs r0, r5, #3\n"
        "bl rt_clock\n"
        "pop {r1, r3, r4, lr}\n"
        "add r3, r0\n"
        "bx lr\n");
}

/* At 0x0804ff46, in place of "movs r1, #0xd; mov r0, r7": r6 is the mixer, r7 the context. */
__attribute__((naked)) void rt_mix_hook(void)
{
    __asm volatile(
        "push {r4, lr}\n"
        "mov r0, r6\n"
        "mov r1, r7\n"
        "bl rt_mix\n"
        "pop {r4, lr}\n"
        "movs r1, #0xd\n"
        "mov r0, r7\n"
        "bx lr\n");
}

/* At 0x0805214c, in place of "bl copy": r5 is the final stage's buffer table. */
__attribute__((naked)) void rt_phones_hook(void)
{
    __asm volatile(
        "mov r3, r5\n"
        "b rt_phones\n");
}

/* At 0x0804fb56, in place of "vldr s1, [r4, #0x30]": the strip routine picks the level it reports to
 * the screens for the send the MIXER page shows (mixer +0xe6c, set by the page). For ids it doesn't
 * know it reports +0x30; for CUE B (and the USB send), report the track's value instead, so the page's faders follow
 * it. r4 is the strip, r8 the mixer, the strip's index is the u16 at the routine's sp + 0x14.
 * Only r0, r1 and s1 change. */
__attribute__((naked)) void rt_level_hook(void)
{
    __asm volatile(
        "push {r0, r1}\n"
        "vldr s1, [r4, #0x30]\n"
        "ldrh.w r0, [r8, #0xe6c]\n"
        "movw r1, %[cueb]\n"
        "cmp r0, r1\n"
        "ldr r1, =%[pre_value]\n"
        "beq 2f\n"
        "movw r1, %[usb]\n"
        "cmp r0, r1\n"
        "bne 1f\n"
        "ldr r1, =%[usb_value]\n"
        "2:\n"
        "push {r1}\n"
        "ldr r1, =%[state]\n"
        "ldr r0, [r1]\n"
        "ldr r1, =%[magic]\n"
        "cmp r0, r1\n"
        "pop {r1}\n"
        "bne 1f\n"
        "ldrh r0, [sp, #0x1c]\n"
        "cmp r0, %[tracks]\n"
        "bhs 1f\n"
        "add r0, r0, r0, lsl #1\n"
        "add r1, r1, r0, lsl #3\n"
        "vldr s1, [r1]\n"
        "1:\n"
        "pop {r0, r1}\n"
        "bx lr\n"
        ".ltorg\n"
        :
        : [cueb] "i"(ID_CUEB), [usb] "i"(ID_USB), [state] "i"(RT_STATE), [magic] "i"(RT_MAGIC),
          [tracks] "i"(TRACKS),
          [pre_value] "i"(RT_STATE + __builtin_offsetof(struct rt_state, pre) + 8),
          [usb_value] "i"(RT_STATE + __builtin_offsetof(struct rt_state, usb) + 8));
}
