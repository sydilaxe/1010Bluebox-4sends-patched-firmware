/* The routing add-on's M7 code, in the empty gap between the cores' images (docs/routing.md). */
MEMORY { GAP (rx) : ORIGIN = 0x080D0000, LENGTH = 0x4000 }
SECTIONS {
  .text : { KEEP(*(.text.rt_mix_hook)) KEEP(*(.text.rt_phones_hook)) KEEP(*(.text.rt_out)) KEEP(*(.text.rt_level_hook)) KEEP(*(.text.rt_usb_hook)) KEEP(*(.text.rt_in)) KEEP(*(.text.rt_in_port))
            KEEP(*(.text.rt_rcv_on_hook)) KEEP(*(.text.rt_rcv_mask_hook)) KEEP(*(.text.rt_rcv_port_hook)) KEEP(*(.text.rt_route_hook)) KEEP(*(.text.rt_fb_integ_hook))
            KEEP(*(.text.rt_usb_service)) KEEP(*(.text.rt_config_desc)) KEEP(*(.text.rt_midi_init)) KEEP(*(.text.rt_midi_tx)) KEEP(*(.text.rt_usb_start))
            KEEP(*(.text.rt_out_hook)) KEEP(*(.text.rt_in_hook)) KEEP(*(.text.rt_clock_hook)) *(.text .text.* .rodata .rodata.*) } > GAP
  /DISCARD/ : { *(.ARM.exidx* .ARM.attributes .comment) }
}
