#include <stddef.h>
#include <stdint.h>

#if defined(__linux__) && defined(__x86_64__) && __has_include(<linux/kvm.h>) && __has_include(<asm/kvm.h>)
#include <linux/kvm.h>
#endif

struct sanguis_exit {
    uint64_t offset;
    uint32_t reason, count;
    uint16_t port;
    uint8_t direction, width;
};

#if defined(KVM_CAP_IMMEDIATE_EXIT) && defined(KVM_SET_TSS_ADDR)
#include <errno.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>

_Static_assert(sizeof(struct kvm_regs) == 18 * sizeof(uint64_t), "x86 GPR layout");
_Static_assert(offsetof(struct kvm_regs, rip) == 16 * sizeof(uint64_t), "x86 RIP");
_Static_assert(sizeof(struct kvm_sregs) == 312, "x86 special registers");
_Static_assert(sizeof(struct kvm_run) <= 4096, "KVM run header");
_Static_assert(KVM_PIO_PAGE_OFFSET == 1, "x86 port I/O page");

int sanguis_kvm_supported(void) { return 1; }
int sanguis_kvm_api(int fd) { return ioctl(fd, KVM_GET_API_VERSION, 0); }
int sanguis_kvm_cap(int fd, int cap) { return ioctl(fd, KVM_CHECK_EXTENSION, cap); }
int sanguis_kvm_size(int fd) { return ioctl(fd, KVM_GET_VCPU_MMAP_SIZE, 0); }
int sanguis_kvm_vm(int fd) { return ioctl(fd, KVM_CREATE_VM, 0); }
int sanguis_kvm_tss(int vm, uint64_t addr) { return ioctl(vm, KVM_SET_TSS_ADDR, addr); }
int sanguis_kvm_cpu(int vm) { return ioctl(vm, KVM_CREATE_VCPU, 0); }

int64_t sanguis_kvm_map(int fd, size_t size) {
    int flags = fd < 0 ? MAP_ANONYMOUS | MAP_PRIVATE : MAP_SHARED;
    void *p = mmap(NULL, size, PROT_READ | PROT_WRITE, flags, fd, 0);
    return p == MAP_FAILED ? -1 : (intptr_t)p;
}

int sanguis_kvm_unmap(int64_t ptr, size_t size) {
    return munmap((void *)(intptr_t)ptr, size);
}

int sanguis_kvm_slot(int vm, int64_t ptr, size_t size) {
    struct kvm_userspace_memory_region slot = {
        .slot = 0, .guest_phys_addr = 0, .memory_size = size, .userspace_addr = ptr
    };
    return ioctl(vm, KVM_SET_USER_MEMORY_REGION, &slot);
}

int sanguis_kvm_page(int64_t ptr, uint8_t *bytes, size_t len, int upload) {
    if (len != 4096) { errno = EINVAL; return -1; }
    void *ram = (void *)(intptr_t)ptr;
    if (upload) memcpy(ram, bytes, len);
    else memcpy(bytes, ram, len);
    return 0;
}

int sanguis_kvm_regs(int cpu, struct kvm_regs *regs, int set) {
    return ioctl(cpu, set ? KVM_SET_REGS : KVM_GET_REGS, regs);
}

int sanguis_kvm_sregs(int cpu, uint8_t *bytes, size_t len, int set) {
    struct kvm_sregs regs = {0};
    if (len != sizeof(regs)) { errno = EINVAL; return -1; }
    if (set) memcpy(&regs, bytes, len);
    int rc = ioctl(cpu, set ? KVM_SET_SREGS : KVM_GET_SREGS, &regs);
    if (!set && rc == 0) memcpy(bytes, &regs, len);
    return rc;
}

int sanguis_kvm_cs(uint8_t *bytes, size_t len, uint64_t base, uint16_t selector) {
    if (len != sizeof(struct kvm_sregs)) { errno = EINVAL; return -1; }
    memcpy(bytes + offsetof(struct kvm_sregs, cs.base), &base, sizeof(base));
    memcpy(bytes + offsetof(struct kvm_sregs, cs.selector), &selector, sizeof(selector));
    return 0;
}

int sanguis_kvm_run(int cpu, int64_t ptr, int immediate, struct sanguis_exit *out) {
    struct kvm_run *run = (void *)(intptr_t)ptr;
    run->immediate_exit = immediate;
    int rc = ioctl(cpu, KVM_RUN, 0);
    run->immediate_exit = 0;
    if (rc < 0) return rc;
    out->reason = run->exit_reason;
    if (out->reason == KVM_EXIT_IO) {
        out->offset = run->io.data_offset;
        out->count = run->io.count;
        out->port = run->io.port;
        out->direction = run->io.direction;
        out->width = run->io.size;
    }
    return rc;
}

int sanguis_kvm_byte(int64_t ptr, size_t len, uint64_t offset, int input) {
    if (offset < 4096 || offset >= 8192 || offset >= len || input < -1 || input > 255) {
        errno = EINVAL;
        return -1;
    }
    uint8_t *data = (uint8_t *)(intptr_t)ptr + offset;
    if (input >= 0) *data = (uint8_t)input;
    return *data;
}

#else
int sanguis_kvm_supported(void) { return 0; }
int sanguis_kvm_api(int fd) { return -1; }
int sanguis_kvm_cap(int fd, int cap) { return -1; }
int sanguis_kvm_size(int fd) { return -1; }
int sanguis_kvm_vm(int fd) { return -1; }
int sanguis_kvm_tss(int vm, uint64_t addr) { return -1; }
int sanguis_kvm_cpu(int vm) { return -1; }
int64_t sanguis_kvm_map(int fd, size_t size) { return -1; }
int sanguis_kvm_unmap(int64_t ptr, size_t size) { return -1; }
int sanguis_kvm_slot(int vm, int64_t ptr, size_t size) { return -1; }
int sanguis_kvm_page(int64_t ptr, uint8_t *bytes, size_t len, int upload) { return -1; }
int sanguis_kvm_regs(int cpu, void *regs, int set) { return -1; }
int sanguis_kvm_sregs(int cpu, uint8_t *bytes, size_t len, int set) { return -1; }
int sanguis_kvm_cs(uint8_t *bytes, size_t len, uint64_t base, uint16_t selector) { return -1; }
int sanguis_kvm_run(int cpu, int64_t ptr, int immediate, struct sanguis_exit *out) { return -1; }
int sanguis_kvm_byte(int64_t ptr, size_t len, uint64_t offset, int input) { return -1; }
#endif
