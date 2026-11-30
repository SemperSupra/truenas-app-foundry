bits 16
org 0x7c00
cli
xor ax,ax
mov ds,ax
mov es,ax
mov ss,ax
mov sp,0x7c00
mov dx,0x3f9
xor al,al
out dx,al
mov dx,0x3fb
mov al,0x80
out dx,al
mov dx,0x3f8
mov al,1
out dx,al
mov dx,0x3f9
xor al,al
out dx,al
mov dx,0x3fb
mov al,3
out dx,al
mov dx,0x3fa
mov al,0xc7
out dx,al
mov dx,0x3fc
mov al,0x0b
out dx,al
mov si,message
cld
next:
lodsb
test al,al
jz idle
mov bl,al
wait_tx:
mov dx,0x3fd
in al,dx
test al,0x20
jz wait_tx
mov dx,0x3f8
mov al,bl
out dx,al
jmp next
idle:
sti
hlt
jmp idle
message db 'FDY_PROFILE_BOOT',13,10,0
times 510-($-$$) db 0
dw 0xaa55
