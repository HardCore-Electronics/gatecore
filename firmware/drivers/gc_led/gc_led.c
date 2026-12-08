// SPDX-License-Identifier: GPL-2.0
/*
 * gc_led: one WS2812-protocol RGB status LED on a K230 GPIO (decision D4, docs/decisions/D4_LED1_Driver.md).
 *
 *   GateCore rev A: LED1 XL-2020RGBC-2812B, DIN from GPIO35 (T14, bank IO26-37 at 3.3 V) via R30 330 R.
 *   Devkit (CanMV K230D Zero): D1 WS2812B-Mini on the same GPIO35, so this module can be tested there first.
 *
 * GPIO35 has no SPI/PWM function, so the frame is bit-banged: 24 bits (GRB, MSB first) with interrupts off,
 * about 30 us per frame. Edges come from direct writes to the DesignWare-style GPIO data register
 * (gpio1 @ 0x9140c000, bit 3); timing comes from the RISC-V time CSR (27 MHz on K230, 37 ns per tick).
 *
 * XL-2020RGBC-2812B timing (datasheet p.8): T0H < 0.47 us, T1H 0.58-1.0 us, bit period >= 1.2 us,
 * reset (latch) >= 80 us low. Only the high times are tight; a longer low time is harmless below the latch time.
 *
 * Usage:  insmod gc_led.ko            ->  /dev/gc-led
 *         echo 00ff00 > /dev/gc-led   ->  green (RRGGBB, hex)
 *         cat /dev/gc-led             ->  last colour written
 *
 * Assumptions: Linux runs on one CPU (the K230D big core), so local_irq_save() makes the frame atomic.
 * Nothing else may drive GPIO35. The direction bit is re-asserted on every frame, because gpiolib keeps a
 * shadow of the direction register and may write it back when another gpio1 line changes direction.
 */
#include <linux/module.h>
#include <linux/miscdevice.h>
#include <linux/fs.h>
#include <linux/io.h>
#include <linux/irqflags.h>
#include <linux/ktime.h>
#include <linux/delay.h>
#include <linux/mutex.h>
#include <linux/uaccess.h>
#include <linux/kernel.h>
#include <asm/timex.h>

#define GPIO_SWPORTA_DR		0x00
#define GPIO_SWPORTA_DDR	0x04
#define TIMEBASE_HZ		27000000UL	/* k230.dtsi timebase-frequency */
#define RESET_US		300		/* latch time between frames (spec >= 80 us) */

static ulong gpio_base = 0x9140c000;	/* gpio1: GPIO32-63 */
module_param(gpio_base, ulong, 0444);
MODULE_PARM_DESC(gpio_base, "GPIO port physical base (default gpio1 0x9140c000)");
static uint gpio_bit = 3;		/* GPIO35 = gpio1 bit 3 */
module_param(gpio_bit, uint, 0444);
MODULE_PARM_DESC(gpio_bit, "bit in the port (default 3 = GPIO35)");
static uint t0h_ns = 300;
module_param(t0h_ns, uint, 0644);
MODULE_PARM_DESC(t0h_ns, "high time of a 0 bit, ns (spec < 470)");
static uint t1h_ns = 800;
module_param(t1h_ns, uint, 0644);
MODULE_PARM_DESC(t1h_ns, "high time of a 1 bit, ns (spec 580-1000)");
static uint bit_ns = 1250;
module_param(bit_ns, uint, 0644);
MODULE_PARM_DESC(bit_ns, "bit period, ns (spec >= 1200)");
static char *boot_colour = "000010";	/* dim blue: "Linux up, daemon not ready" */
module_param(boot_colour, charp, 0444);
MODULE_PARM_DESC(boot_colour, "RRGGBB written at load (empty = leave the LED alone)");

static void __iomem *regs;
static DEFINE_MUTEX(lock);
static u32 cur_rgb;
static ktime_t last_end;
static u32 frames, slow_frames;

static inline unsigned long ns_to_ticks(unsigned int ns)
{
	return DIV_ROUND_UP((unsigned long)ns * (TIMEBASE_HZ / 1000000UL), 1000UL);
}

static void send_frame(u32 rgb)
{
	u32 grb = ((rgb >> 8) & 0xff) << 16 | ((rgb >> 16) & 0xff) << 8 | (rgb & 0xff);
	unsigned long t0h = ns_to_ticks(t0h_ns), t1h = ns_to_ticks(t1h_ns), tbit = ns_to_ticks(bit_ns);
	u32 mask = BIT(gpio_bit), lo, hi;
	cycles_t t, start;
	unsigned long flags;
	s64 since;
	int i;

	since = ktime_us_delta(ktime_get(), last_end);
	if (since >= 0 && since < RESET_US)
		udelay(RESET_US - since);

	local_irq_save(flags);
	writel(readl(regs + GPIO_SWPORTA_DDR) | mask, regs + GPIO_SWPORTA_DDR);	/* output */
	lo = readl(regs + GPIO_SWPORTA_DR) & ~mask;
	hi = lo | mask;
	writel(lo, regs + GPIO_SWPORTA_DR);
	start = get_cycles();
	for (i = 23; i >= 0; i--) {
		unsigned long th = (grb >> i) & 1 ? t1h : t0h;

		t = get_cycles();
		writel(hi, regs + GPIO_SWPORTA_DR);
		while (get_cycles() - t < th)
			;
		writel(lo, regs + GPIO_SWPORTA_DR);
		while (get_cycles() - t < tbit)
			;
	}
	t = get_cycles() - start;
	local_irq_restore(flags);

	last_end = ktime_get();
	frames++;
	if (t > 24 * tbit + 24 * ns_to_ticks(200))	/* each bit > 200 ns late on average: MMIO stall */
		slow_frames++;
}

static ssize_t gc_led_write(struct file *f, const char __user *buf, size_t len, loff_t *off)
{
	char s[16];
	u32 rgb;

	if (len == 0 || len >= sizeof(s))
		return -EINVAL;
	if (copy_from_user(s, buf, len))
		return -EFAULT;
	s[len] = 0;
	strim(s);
	if (strlen(s) != 6 || kstrtou32(s, 16, &rgb))
		return -EINVAL;
	mutex_lock(&lock);
	send_frame(rgb);
	cur_rgb = rgb;
	mutex_unlock(&lock);
	return len;
}

static ssize_t gc_led_read(struct file *f, char __user *buf, size_t len, loff_t *off)
{
	char s[64];
	int n = scnprintf(s, sizeof(s), "%06x frames %u slow %u\n", cur_rgb, frames, slow_frames);

	return simple_read_from_buffer(buf, len, off, s, n);
}

static const struct file_operations gc_led_fops = {
	.owner = THIS_MODULE,
	.write = gc_led_write,
	.read = gc_led_read,
	.llseek = noop_llseek,
};

static struct miscdevice gc_led_dev = {
	.minor = MISC_DYNAMIC_MINOR,
	.name = "gc-led",
	.fops = &gc_led_fops,
	.mode = 0666,
};

static int __init gc_led_init(void)
{
	u32 rgb;
	int ret;

	if (gpio_bit > 31)
		return -EINVAL;
	regs = ioremap(gpio_base, 0x100);
	if (!regs)
		return -ENOMEM;
	ret = misc_register(&gc_led_dev);
	if (ret) {
		iounmap(regs);
		return ret;
	}
	last_end = ktime_get();
	if (boot_colour && strlen(boot_colour) == 6 && !kstrtou32(boot_colour, 16, &rgb)) {
		mutex_lock(&lock);
		send_frame(rgb);
		cur_rgb = rgb;
		mutex_unlock(&lock);
	}
	pr_info("gc_led: /dev/gc-led on GPIO port 0x%lx bit %u (T0H %u / T1H %u / bit %u ns)\n",
		gpio_base, gpio_bit, t0h_ns, t1h_ns, bit_ns);
	return 0;
}

static void __exit gc_led_exit(void)
{
	mutex_lock(&lock);
	send_frame(0);			/* LED off */
	mutex_unlock(&lock);
	misc_deregister(&gc_led_dev);
	iounmap(regs);
}

module_init(gc_led_init);
module_exit(gc_led_exit);
MODULE_DESCRIPTION("GateCore WS2812-protocol status LED (bit-banged GPIO)");
MODULE_LICENSE("GPL");
