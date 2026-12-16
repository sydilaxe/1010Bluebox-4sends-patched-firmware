/* The routing add-on's M7 code, in the empty gap between the cores' images (docs/routing.md). */
MEMORY { GAP (rx) : ORIGIN = 0x080D0000, LENGTH = 0x4000 }
SECTIONS {
  .text : { KEEP(*(.text.rt_mix_hook)) KEEP(*(.text.rt_phones_hook)) KEEP(*(.text.rt_out)) KEEP(*(.text.rt_level_hook)) KEEP(*(.text.rt_usb_hook)) *(.text .text.* .rodata .rodata.*) } > GAP
  /DISCARD/ : { *(.ARM.exidx* .ARM.attributes .comment) }
}
