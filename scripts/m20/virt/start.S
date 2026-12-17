// QEMU virt, one CPU, direct ELF kernel boot at EL1.
.section .text.boot,"ax"
.global _start
_start:
    ldr x0, =__stack_top
    mov sp, x0
    mrs x0, cpacr_el1
    orr x0, x0, #(3 << 20)
    msr cpacr_el1, x0
    isb
    ldr x0, =__bss_start
    ldr x1, =__bss_end
1:  cmp x0, x1
    b.hs 2f
    str xzr, [x0], #8
    b 1b
2:  sub sp, sp, #16
    mov x0, sp
    bl naxus_run
    cbnz w0, 3f
    ldr d0, [sp]
    mov x1, #42
    scvtf d1, x1
    fcmp d0, d1
    b.ne 3f
    mov w1, #33
    bl putc
3:  wfe
    b 3b

// Naxus string ABI: borrowed {data, byte length}.
.global nx_uart_write
nx_uart_write:
    ldp x2, x3, [x0]
    mov x6, x30
4:  cbz x3, 5f
    ldrb w1, [x2], #1
    bl putc
    sub x3, x3, #1
    b 4b
5:  ret x6
putc:
    mov x4, #0x09000000
6:  ldr w5, [x4, #0x18]
    tbnz w5, #5, 6b
    str w1, [x4]
    ret
