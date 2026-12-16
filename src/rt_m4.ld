/* The routing add-on's M4 code (the screens), after the M7 code in the same gap (docs/routing.md). */
MEMORY { GAP (rx) : ORIGIN = 0x080D4000, LENGTH = 0x2000 }
SECTIONS {
  .text : { KEEP(*(.text.rt_defs)) KEEP(*(.text.rt_track_defaults)) KEEP(*(.text.rt_main_defaults))
            KEEP(*(.text.rt_select)) KEEP(*(.text.rt_select_button)) KEEP(*(.text.rt_fader_hook)) KEEP(*(.text.rt_arrow_hook))
            KEEP(*(.text.rt_knob_event)) KEEP(*(.text.rt_track_id_r3)) KEEP(*(.text.rt_track_id_r1))
            KEEP(*(.text.rt_track_id_r2))
            *(.text .text.* .rodata .rodata.*) } > GAP
  .data : { *(.data .data.* .bss .bss.*) } > GAP
  /DISCARD/ : { *(.ARM.exidx* .ARM.attributes .comment) }
}
