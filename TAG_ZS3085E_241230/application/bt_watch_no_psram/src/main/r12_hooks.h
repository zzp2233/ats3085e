/* Single core. Arm only inside the serialized synchronous SPI call. */
struct r12_data *volatile r12_window;
static inline void r12_arm(uint32_t frame, unsigned int index)
{
    struct r12_data *d = &r11_storage.trace.sched;
    d->frame = frame;
    d->index = index;
    __asm__ volatile("" ::: "memory");
    r12_window = d;
}
static inline void r12_disarm(void)
{
    r12_window = NULL;
    __asm__ volatile("" ::: "memory");
}

/* Only the outer invocation owns the time interval. No allocation or printing. */
void r12_dispatch(const void *arg, void (*handler)(const void *))
{
    struct r12_data *d = r12_window;
    if(!d) {
        handler(arg);
        return;
    }
    if(d->inside) {
        ++d->nested;
        handler(arg);
        return;
    }
    d->inside = 1;
    uint32_t ipsr;
    __asm__ volatile("mrs %0, ipsr" : "=r"(ipsr));
    uint32_t start = k_cycle_get_32();
    handler(arg);
    uint32_t cycles = k_cycle_get_32() - start;
    unsigned int num = ipsr - 16u;
    if(num < ARRAY_SIZE(d->irq)) {
        struct r12_irq *q = &d->irq[num];
        ++q->n;
        if(UINT32_MAX - q->cycles < cycles)
            d->error |= 1u;
        q->cycles += cycles;
        d->slots[d->index].irq += cycles;
        if(cycles > q->peak) {
            q->peak = cycles;
            q->frame = d->frame;
        }
    } else {
        d->error |= 2u;
    }
    __asm__ volatile("" ::: "memory");
    d->inside = 0;
}

/* IRQ may interrupt a clock read. Re-read until the IRQ accumulator is stable. */
static __attribute__((noinline)) void r12_switch(struct r12_data *d, struct k_thread *next)
{
    struct r12_slot *s = &d->slots[d->index];
    const volatile uint32_t *irq = &s->irq;
    uint32_t now, sample;
    sample = *irq;
    now = k_cycle_get_32();
    if(sample != *irq) {
        sample = *irq;
        now = k_cycle_get_32();
        if(sample != *irq)
            d->error |= 32u;
    }
    ++d->switches;
    if(d->running) {
        struct r12_thread *v = &d->threads[d->running - 1u];
        uint32_t dt = now - d->stamp;
        uint32_t nested = sample - d->previous_irq;
        if(nested > dt) {
            d->error |= 4u;
        } else {
            uint32_t net = dt - nested;
            ++v->n;
            if(UINT32_MAX - v->cycles < net)
                d->error |= 8u;
            v->cycles += net;
            v->slow += net > 32000u;
            if(net > v->peak) {
                v->peak = net;
                v->frame = d->frame;
            }
            s->away += net;
            if(net > s->largest) {
                s->largest = net;
                s->who = d->running;
            }
        }
        d->running = 0;
    }
    if(next == d->owner)
        return;
    for(unsigned int i = 0; i < ARRAY_SIZE(d->threads); ++i) {
        struct r12_thread *v = &d->threads[i];
        if(!v->thread) {
            v->thread = next;
            for(unsigned int j = 0; j < sizeof(v->name)-1; ++j) {
                char ch = next->name[j];
                if(!ch)
                    break;
                v->name[j] = ch > ' ' && ch <= '~' ? ch : '_';
            }
        }
        if(v->thread == next) {
            d->running = i+1;
            d->previous_irq = sample;
            d->stamp = now;
            return;
        }
    }
    d->error |= 16u;
}

extern void __real_z_thread_mark_switched_in(void);
void __wrap_z_thread_mark_switched_in(void)
{
    __real_z_thread_mark_switched_in();
    struct r12_data *d = r12_window;
    if(d)
        r12_switch(d, k_current_get());
}

/* Correlate at frame granularity. Intervals in the same frame may overlap. */
static inline void r12_match(struct r11_trace *d, unsigned int k, uint32_t cycles,
                             const struct r12_slot *slot)
{
    struct r12_coincidence *m = &d->sched.stage[k];
    if(cycles > d->m[k].peak) {
        m->peak_away = slot->away;
        m->peak_irq = slot->irq;
        m->who = slot->who;
    }
    if(cycles > 32000u) {
        ++m->n;
        m->away += slot->away;
        m->irq += slot->irq;
        m->switched += slot->away != 0u;
    }
}

static __attribute__((noinline)) void r12_report(const struct shell *sh, uint32_t tid)
{
    struct r12_data *d = &r11_storage.trace.sched;
    shell_print(sh,"P4R12 RUN tid=%u switches=%u nest=%u err=%u open=%u",
                tid,d->switches,d->nested,d->error,d->running);
    for(unsigned int i=0;i<ARRAY_SIZE(d->threads);++i) {
        struct r12_thread *v=&d->threads[i];
        if(v->thread)
            shell_print(sh,"P4R12 TASK id=%u name=%s n=%u cy=%u max=%u frame=%u slow=%u",
                        i+1,v->name[0]?v->name:"-",v->n,v->cycles,v->peak,v->frame,v->slow);
    }
    for(unsigned int i=0;i<ARRAY_SIZE(d->irq);++i) {
        struct r12_irq *v=&d->irq[i];
        if(v->n)
            shell_print(sh,"P4R12 IRQ i=%u n=%u cy=%u max=%u frame=%u",i,v->n,v->cycles,v->peak,v->frame);
    }
    for(unsigned int i=0;i<ARRAY_SIZE(d->stage);++i) {
        struct r12_coincidence *v=&d->stage[i];
        shell_print(sh,"P4R12 HIT i=%u n=%u sw=%u away=%u irq=%u paway=%u pirq=%u who=%u",
                    i,v->n,v->switched,v->away,v->irq,v->peak_away,v->peak_irq,v->who);
    }
}
