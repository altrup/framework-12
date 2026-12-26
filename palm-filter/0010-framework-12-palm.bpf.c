// SPDX-License-Identifier: GPL-2.0-only
/*
 * Marks large touches on the Framework Laptop 12 touchscreen as palms.
 *
 * The screen sends a size and a "confidence" bit for each touch. Without the bit, the kernel
 * reports the touch as a palm. This filter clears it for touches above the size limit.
 */
#include "vmlinux.h"
#include "hid_bpf.h"
#include "hid_bpf_helpers.h"
#include <bpf/bpf_tracing.h>

#define VID_ILITEK 0x222A
#define PID_FRAMEWORK_12 0x5539
#define RDESC_SIZE 837

#define TOUCH_REPORT 4
#define REPORT_SIZE 57
#define FINGERS 5	/* per report */
#define FINGER_SIZE 10
#define COUNT_OFFSET 54
#define ID_MASK 0x3f
#define TIP 0x40
#define CONFIDENCE 0x80

#define DEFAULT_LIMIT 2500
#define MIN_LIMIT 1200	/* fingertips reach almost this size */

HID_BPF_CONFIG(
	HID_DEVICE(BUS_I2C, HID_GROUP_ANY, VID_ILITEK, PID_FRAMEWORK_12)
);

/* The loader fills this in from "--property PALM_SIZE_LIMIT=...". */
char UDEV_PROP_PALM_SIZE_LIMIT[8];

static __u8 is_palm[ID_MASK + 1];
static __u32 fingers_left;

static __u32 size_limit(void)
{
	__u32 limit = 0;

	for (int i = 0; i < 5; i++) {
		char c = UDEV_PROP_PALM_SIZE_LIMIT[i];

		if (c < '0' || c > '9')
			break;
		limit = limit * 10 + (c - '0');
	}
	if (!limit)
		return DEFAULT_LIMIT;
	return limit < MIN_LIMIT ? MIN_LIMIT : limit;
}

SEC(HID_BPF_DEVICE_EVENT)
int BPF_PROG(palm_event, struct hid_bpf_ctx *hctx)
{
	__u8 *data = hid_bpf_get_data(hctx, 0, REPORT_SIZE);
	__u32 limit = size_limit();

	if (!data || data[0] != TOUCH_REPORT)
		return 0;

	/* With more than 5 fingers, the first report has the total and the next one has 0. */
	if (data[COUNT_OFFSET])
		fingers_left = data[COUNT_OFFSET];

	for (int i = 0; i < FINGERS && fingers_left; i++, fingers_left--) {
		__u8 *finger = data + 1 + i * FINGER_SIZE;
		__u8 id = finger[0] & ID_MASK;
		__u32 width = finger[6] | finger[7] << 8;
		__u32 height = finger[8] | finger[9] << 8;
		__u8 touching = finger[0] & TIP;

		if (touching && (width > limit || height > limit))
			is_palm[id] = 1;
		if (is_palm[id])
			finger[0] &= ~CONFIDENCE;
		if (!touching)
			is_palm[id] = 0;
	}
	return 0;
}

HID_BPF_OPS(palm_filter) = {
	.hid_device_event = (void *)palm_event,
};

SEC("syscall")
int probe(struct hid_bpf_probe_args *ctx)
{
	/* Another firmware can use another report layout. */
	ctx->retval = ctx->rdesc_size == RDESC_SIZE ? 0 : -EINVAL;
	return 0;
}

char _license[] SEC("license") = "GPL";
