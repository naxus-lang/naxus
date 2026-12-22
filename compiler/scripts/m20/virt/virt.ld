ENTRY(_start)
MEMORY { RAM (rwx) : ORIGIN = 0x40080000, LENGTH = 16M }
SECTIONS {
 .text : { KEEP(*(.text.boot)) *(.text .text.*) } > RAM
 .rodata : { *(.rodata .rodata.*) } > RAM
 .data : { *(.data .data.*) } > RAM
 .bss (NOLOAD) : {
   . = ALIGN(8); __bss_start = .;
   *(.bss .bss.* COMMON)
   . = ALIGN(8); __bss_end = .;
 } > RAM
 .stack (NOLOAD) : { . = ALIGN(16); . += 256K; __stack_top = .; } > RAM
}
