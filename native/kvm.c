#include <stddef.h>
#include <stdint.h>

#if defined(__linux__) && defined(__x86_64__) && __has_include(<linux/kvm.h>) && __has_include(<asm/kvm.h>)
#include <linux/kvm.h>
#endif

struct sangulum_exit {
    uint64_t offset;
    uint32_t reason, count, value;
    uint16_t port;
    uint8_t direction, width;
};

#if defined(KVM_CAP_IMMEDIATE_EXIT) && defined(KVM_SET_TSS_ADDR) && defined(KVM_EXIT_MMIO) && \
    defined(KVM_CREATE_IRQCHIP) && defined(KVM_IRQ_LINE) && defined(KVM_CREATE_PIT2) && \
    defined(KVM_GET_SUPPORTED_CPUID) && defined(KVM_SET_CPUID2) && defined(KVM_GET_LAPIC)
#include <errno.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>

_Static_assert(sizeof(struct kvm_regs) == 18 * sizeof(uint64_t), "x86 GPR layout");
_Static_assert(offsetof(struct kvm_regs, rip) == 16 * sizeof(uint64_t), "x86 RIP");
_Static_assert(sizeof(struct kvm_sregs) == 312, "x86 special registers");
_Static_assert(sizeof(struct kvm_run) <= 4096, "KVM run header");
_Static_assert(KVM_PIO_PAGE_OFFSET == 1, "x86 port I/O page");
_Static_assert(sizeof(struct kvm_segment) == 24 && offsetof(struct kvm_segment, selector) == 12,
               "x86 segment layout");
_Static_assert(offsetof(struct kvm_sregs, gdt) == 192 && offsetof(struct kvm_sregs, cr0) == 224 &&
               offsetof(struct kvm_sregs, cr3) == 240 && offsetof(struct kvm_sregs, cr4) == 248 &&
               offsetof(struct kvm_sregs, efer) == 264, "x86 long mode layout");
_Static_assert(sizeof(struct kvm_cpuid2) == 8 && sizeof(struct kvm_cpuid_entry2) == 40,
               "x86 CPUID layout");

int sangulum_kvm_supported(void) { return 1; }
#define SANGULUM_KVM_HOST 1
int sangulum_kvm_api(int fd) { return ioctl(fd, KVM_GET_API_VERSION, 0); }
int sangulum_kvm_cap(int fd, int cap) { return ioctl(fd, KVM_CHECK_EXTENSION, cap); }
int sangulum_kvm_size(int fd) { return ioctl(fd, KVM_GET_VCPU_MMAP_SIZE, 0); }
int sangulum_kvm_vm(int fd) { return ioctl(fd, KVM_CREATE_VM, 0); }
int sangulum_kvm_tss(int vm, uint64_t addr) { return ioctl(vm, KVM_SET_TSS_ADDR, addr); }
int sangulum_kvm_cpu(int vm) { return ioctl(vm, KVM_CREATE_VCPU, 0); }
int sangulum_kvm_irqchip(int vm) { return ioctl(vm, KVM_CREATE_IRQCHIP, 0); }

int sangulum_kvm_pit(int vm) {
    struct kvm_pit_config config = {0};
    return ioctl(vm, KVM_CREATE_PIT2, &config);
}

int sangulum_kvm_irq(int vm, uint32_t line, uint32_t level) {
    struct kvm_irq_level irq = {.irq = line, .level = level};
    return ioctl(vm, KVM_IRQ_LINE, &irq);
}

int sangulum_kvm_cpuid(int fd, uint8_t *bytes, size_t len, int set) {
    uint32_t count;
    if (len < sizeof(struct kvm_cpuid2)) { errno = EINVAL; return -1; }
    memcpy(&count, bytes, sizeof(count));
    if (len != sizeof(struct kvm_cpuid2) + (size_t)count * sizeof(struct kvm_cpuid_entry2)) {
        errno = EINVAL;
        return -1;
    }
    if (set == 2) {
#ifdef KVM_GET_CPUID2
        return ioctl(fd, KVM_GET_CPUID2, bytes);
#else
        errno = ENOTSUP;
        return -1;
#endif
    }
    return ioctl(fd, set ? KVM_SET_CPUID2 : KVM_GET_SUPPORTED_CPUID, bytes);
}

int sangulum_kvm_lapic(int cpu, uint8_t *bytes, size_t len, int set) {
    if (len != sizeof(struct kvm_lapic_state)) { errno = EINVAL; return -1; }
    return ioctl(cpu, set ? KVM_SET_LAPIC : KVM_GET_LAPIC, bytes);
}

int64_t sangulum_kvm_map(int fd, size_t size) {
    int flags = fd < 0 ? MAP_ANONYMOUS | MAP_PRIVATE : MAP_SHARED;
    void *p = mmap(NULL, size, PROT_READ | PROT_WRITE, flags, fd, 0);
    return p == MAP_FAILED ? -1 : (intptr_t)p;
}

int sangulum_kvm_unmap(int64_t ptr, size_t size) {
    return munmap((void *)(intptr_t)ptr, size);
}

int sangulum_kvm_load(int64_t ptr, size_t size, size_t at, const uint8_t *data, size_t len,
                     size_t offset, size_t copied, size_t total) {
    if (at > size || total > size - at || offset > len || copied > len - offset || copied > total) {
        errno = EINVAL;
        return -1;
    }
    uint8_t *dest = (uint8_t *)(intptr_t)ptr + at;
    if (copied) memcpy(dest, data + offset, copied);
    memset(dest + copied, 0, total - copied);
    return 0;
}

int sangulum_kvm_slot(int vm, int64_t ptr, size_t size) {
    struct kvm_userspace_memory_region slot = {
        .slot = 0, .guest_phys_addr = 0, .memory_size = size, .userspace_addr = ptr
    };
    return ioctl(vm, KVM_SET_USER_MEMORY_REGION, &slot);
}

int sangulum_kvm_read(int64_t ptr, size_t size, size_t at, uint8_t *bytes, size_t len) {
    if (at > size || len > size - at) { errno = EINVAL; return -1; }
    memcpy(bytes, (uint8_t *)(intptr_t)ptr + at, len);
    return 0;
}

int sangulum_kvm_page(int64_t ptr, uint8_t *bytes, size_t len, int upload) {
    if (len != 4096) { errno = EINVAL; return -1; }
    void *ram = (void *)(intptr_t)ptr;
    if (upload) memcpy(ram, bytes, len);
    else memcpy(bytes, ram, len);
    return 0;
}

int sangulum_kvm_regs(int cpu, struct kvm_regs *regs, int set) {
    return ioctl(cpu, set ? KVM_SET_REGS : KVM_GET_REGS, regs);
}

int sangulum_kvm_sregs(int cpu, uint8_t *bytes, size_t len, int set) {
    struct kvm_sregs regs = {0};
    if (len != sizeof(regs)) { errno = EINVAL; return -1; }
    if (set) memcpy(&regs, bytes, len);
    int rc = ioctl(cpu, set ? KVM_SET_SREGS : KVM_GET_SREGS, &regs);
    if (!set && rc == 0) memcpy(bytes, &regs, len);
    return rc;
}

int sangulum_kvm_cs(uint8_t *bytes, size_t len, uint64_t base, uint16_t selector) {
    if (len != sizeof(struct kvm_sregs)) { errno = EINVAL; return -1; }
    memcpy(bytes + offsetof(struct kvm_sregs, cs.base), &base, sizeof(base));
    memcpy(bytes + offsetof(struct kvm_sregs, cs.selector), &selector, sizeof(selector));
    return 0;
}

int sangulum_kvm_run(int cpu, int64_t ptr, int immediate, struct sangulum_exit *out) {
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
    } else if (out->reason == KVM_EXIT_MMIO) {
        out->offset = run->mmio.phys_addr;
        out->direction = run->mmio.is_write;
        out->count = run->mmio.len;
        if (out->direction && out->count == sizeof(out->value))
            memcpy(&out->value, run->mmio.data, sizeof(out->value));
    }
    return rc;
}

int sangulum_kvm_mmio_reply(int64_t ptr, uint32_t value) {
    struct kvm_run *run = (void *)(intptr_t)ptr;
    if (run->exit_reason != KVM_EXIT_MMIO || run->mmio.is_write ||
        run->mmio.len != sizeof(value)) { errno = EINVAL; return -1; }
    memcpy(run->mmio.data, &value, sizeof(value));
    return 0;
}

int sangulum_kvm_byte(int64_t ptr, size_t len, uint64_t offset, int input) {
    if (offset < 4096 || offset >= 8192 || offset >= len || input < -1 || input > 255) {
        errno = EINVAL;
        return -1;
    }
    uint8_t *data = (uint8_t *)(intptr_t)ptr + offset;
    if (input >= 0) *data = (uint8_t)input;
    return *data;
}

#else
int sangulum_kvm_supported(void) { return 0; }
int sangulum_kvm_api(int fd) { return -1; }
int sangulum_kvm_cap(int fd, int cap) { return -1; }
int sangulum_kvm_size(int fd) { return -1; }
int sangulum_kvm_vm(int fd) { return -1; }
int sangulum_kvm_tss(int vm, uint64_t addr) { return -1; }
int sangulum_kvm_cpu(int vm) { return -1; }
int sangulum_kvm_irqchip(int vm) { return -1; }
int sangulum_kvm_pit(int vm) { return -1; }
int sangulum_kvm_irq(int vm, uint32_t line, uint32_t level) { return -1; }
int sangulum_kvm_cpuid(int fd, uint8_t *bytes, size_t len, int set) { return -1; }
int sangulum_kvm_lapic(int cpu, uint8_t *bytes, size_t len, int set) { return -1; }
int64_t sangulum_kvm_map(int fd, size_t size) { return -1; }
int sangulum_kvm_unmap(int64_t ptr, size_t size) { return -1; }
int sangulum_kvm_load(int64_t ptr, size_t size, size_t at, const uint8_t *data, size_t len,
                     size_t offset, size_t copied, size_t total) { return -1; }
int sangulum_kvm_slot(int vm, int64_t ptr, size_t size) { return -1; }
int sangulum_kvm_read(int64_t ptr, size_t size, size_t at, uint8_t *bytes, size_t len) { return -1; }
int sangulum_kvm_mmio_reply(int64_t ptr, uint32_t value) { return -1; }
int sangulum_kvm_page(int64_t ptr, uint8_t *bytes, size_t len, int upload) { return -1; }
int sangulum_kvm_regs(int cpu, void *regs, int set) { return -1; }
int sangulum_kvm_sregs(int cpu, uint8_t *bytes, size_t len, int set) { return -1; }
int sangulum_kvm_cs(uint8_t *bytes, size_t len, uint64_t base, uint16_t selector) { return -1; }
int sangulum_kvm_run(int cpu, int64_t ptr, int immediate, struct sangulum_exit *out) { return -1; }
int sangulum_kvm_byte(int64_t ptr, size_t len, uint64_t offset, int input) { return -1; }
#endif

#if defined(SANGULUM_KVM_HOST) && defined(KVM_GET_XSAVE2) && defined(KVM_SET_XSAVE) && defined(KVM_CAP_XSAVE2) && \
    defined(KVM_GET_SREGS2) && defined(KVM_SET_SREGS2) && defined(KVM_GET_CPUID2) && \
    defined(KVM_GET_TSC_KHZ) && defined(KVM_GET_XCRS) && defined(KVM_SET_XCRS) && \
    defined(KVM_GET_VCPU_EVENTS) && defined(KVM_SET_VCPU_EVENTS) && defined(KVM_VCPUEVENT_VALID_SHADOW) && \
    defined(KVM_GET_PIT2) && defined(KVM_SET_PIT2) && defined(KVM_GET_CLOCK) && defined(KVM_SET_CLOCK) && \
    defined(KVM_GET_DEBUGREGS) && defined(KVM_SET_DEBUGREGS) && defined(KVM_GET_MP_STATE) && defined(KVM_SET_MP_STATE) && \
    defined(KVM_GET_IRQCHIP) && defined(KVM_SET_IRQCHIP) && defined(KVM_GET_MSR_INDEX_LIST) && \
    defined(KVM_GET_MSRS) && defined(KVM_SET_MSRS)
_Static_assert(sizeof(struct kvm_msr_list) == 4 && sizeof(struct kvm_msrs) == 8 &&
               sizeof(struct kvm_msr_entry) == 16 && offsetof(struct kvm_msr_entry, data) == 8,
               "x86 MSR layout");
_Static_assert(offsetof(struct kvm_clock_data, flags) == 8 &&
               offsetof(struct kvm_pit_channel_state, count_load_time) == 16 &&
               sizeof(struct kvm_pit_channel_state) == 24, "x86 clock layout");
_Static_assert(offsetof(struct kvm_vcpu_events, flags) == 20 &&
               KVM_VCPUEVENT_VALID_NMI_PENDING == 1 && KVM_VCPUEVENT_VALID_SIPI_VECTOR == 2 &&
               KVM_VCPUEVENT_VALID_SHADOW == 4, "x86 event layout");

int sangulum_kvm_state_supported(void) { return 1; }
int sangulum_kvm_tsc_khz(int cpu) { return ioctl(cpu, KVM_GET_TSC_KHZ, 0); }

int sangulum_kvm_indices(int fd, uint8_t *bytes, size_t len) {
    uint32_t count;
    if (len < sizeof(count)) { errno = EINVAL; return -1; }
    memcpy(&count, bytes, sizeof(count));
    if (len != sizeof(count) + (size_t)count * sizeof(uint32_t)) { errno = EINVAL; return -1; }
    return ioctl(fd, KVM_GET_MSR_INDEX_LIST, bytes);
}

int sangulum_kvm_msrs(int cpu, uint8_t *bytes, size_t len, int set) {
    uint32_t count;
    if (len < sizeof(struct kvm_msrs)) { errno = EINVAL; return -1; }
    memcpy(&count, bytes, sizeof(count));
    if (len != sizeof(struct kvm_msrs) + (size_t)count * sizeof(struct kvm_msr_entry)) {
        errno = EINVAL;
        return -1;
    }
    return ioctl(cpu, set ? KVM_SET_MSRS : KVM_GET_MSRS, bytes);
}

int sangulum_kvm_xsave(int vm, int cpu, uint8_t *bytes, size_t len, int set) {
    int size = ioctl(vm, KVM_CHECK_EXTENSION, KVM_CAP_XSAVE2);
    if (size < 0) return -1;
    if (len < sizeof(struct kvm_xsave) || len != (size_t)size) { errno = EINVAL; return -1; }
    return ioctl(cpu, set ? KVM_SET_XSAVE : KVM_GET_XSAVE2, bytes);
}

int sangulum_kvm_state(int fd, uint32_t part, uint8_t *bytes, size_t len, int set) {
#define STATE(id, type, name) \
    case id: \
        if (len != sizeof(struct type)) break; \
        return ioctl(fd, set ? KVM_SET_##name : KVM_GET_##name, bytes)
    switch (part) {
        STATE(1, kvm_irqchip, IRQCHIP);
        STATE(2, kvm_pit_state2, PIT2);
        STATE(3, kvm_clock_data, CLOCK);
        STATE(4, kvm_mp_state, MP_STATE);
        STATE(5, kvm_sregs2, SREGS2);
        STATE(6, kvm_debugregs, DEBUGREGS);
        STATE(7, kvm_xcrs, XCRS);
        STATE(8, kvm_vcpu_events, VCPU_EVENTS);
    }
#undef STATE
    errno = EINVAL;
    return -1;
}
#else
int sangulum_kvm_state_supported(void) { return 0; }
int sangulum_kvm_tsc_khz(int cpu) { return -1; }
int sangulum_kvm_indices(int fd, uint8_t *bytes, size_t len) { return -1; }
int sangulum_kvm_msrs(int cpu, uint8_t *bytes, size_t len, int set) { return -1; }
int sangulum_kvm_xsave(int vm, int cpu, uint8_t *bytes, size_t len, int set) { return -1; }
int sangulum_kvm_state(int fd, uint32_t part, uint8_t *bytes, size_t len, int set) { return -1; }
#endif
