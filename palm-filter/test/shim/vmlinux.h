// Lets the filter compile as a normal library, so that the test can call it.
#include <stddef.h>
typedef unsigned char __u8;
typedef unsigned int __u32;
#define EINVAL 22
#define BUS_I2C 0x18
#define HID_GROUP_ANY 0
#define SEC(name)
#define BPF_PROG(name, ...) name(__VA_ARGS__)
#define HID_DEVICE(...)
#define HID_BPF_CONFIG(...) struct unused_config
#define HID_BPF_OPS(name) struct hid_bpf_ops name
struct hid_bpf_ctx { __u32 size; __u8 *data; };
struct hid_bpf_ops { void *hid_device_event; };
struct hid_bpf_probe_args { unsigned int hid, rdesc_size; unsigned char rdesc[4096]; int retval; };
static __u8 *hid_bpf_get_data(struct hid_bpf_ctx *ctx, unsigned offset, size_t size)
{
	return offset + size <= ctx->size ? ctx->data + offset : NULL;
}
