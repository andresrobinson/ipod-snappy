#ifndef SNAPPY_INPUT_H
#define SNAPPY_INPUT_H
/* Single CPU producer (USB) / consumer (stock input task). Publication and
 * removal run with interrupts masked; no stock/UI calls occur in that region.
 * Time comparisons are modulo 2^32 (USEC_TIMER wraps every ~71 minutes). */
#define SNAPPY_INPUT_CAP 16u
#define SNAPPY_INPUT_SPACING_US 60000u
#define SNAPPY_INPUT_RELEASE_US 2500000u
#define SNAPPY_INPUT_WHEEL_MAX 35
struct snappy_input_command { uint8_t kind, value, down, reserved; uint32_t submitted_us; };
struct snappy_input_queue {
    struct snappy_input_command commands[SNAPPY_INPUT_CAP];
    uint32_t head, tail, last_us, clock_valid, held_key, held_since, held_mask, held_submitted;
    uint32_t accepted, consumed, refused, auto_releases, requested_key;
};
static int snappy_input_push(volatile struct snappy_input_queue *q,
                            uint32_t kind, uint32_t value, uint32_t down, uint32_t now) {
    if ((kind == 'K' && ((down && q->requested_key) ||
                         (!down && q->requested_key != value))) ||
        (kind == 'W' && q->requested_key)) { ++q->refused; return 0; }
    uint32_t next = (q->head + 1u) & (SNAPPY_INPUT_CAP - 1u);
    if (next == q->tail) { ++q->refused; return 0; }
    q->commands[q->head].kind = kind;
    q->commands[q->head].value = value;
    q->commands[q->head].down = down;
    q->commands[q->head].reserved = 0u;
    q->commands[q->head].submitted_us = now;
    q->head = next;
    if (kind == 'K') q->requested_key = down ? value : 0u;
    ++q->accepted;
    return 1;
}
static int snappy_input_due(const volatile struct snappy_input_queue *q,
                           uint32_t now) {
    return !q->clock_valid || (uint32_t)(now - q->last_us) >= SNAPPY_INPUT_SPACING_US;
}
static int snappy_input_pop(volatile struct snappy_input_queue *q, uint32_t now,
                           struct snappy_input_command *out) {
    if (q->head == q->tail || !snappy_input_due(q, now)) return 0;
    if (q->held_key && q->commands[q->tail].kind == 'K' &&
        !q->commands[q->tail].down && q->commands[q->tail].value == q->held_key &&
        (uint32_t)(now - q->held_since) <
        (uint32_t)(q->commands[q->tail].submitted_us - q->held_submitted)) return 0;
    out->kind = q->commands[q->tail].kind;
    out->value = q->commands[q->tail].value;
    out->down = q->commands[q->tail].down;
    out->submitted_us = q->commands[q->tail].submitted_us;
    int32_t delta = (int8_t)out->value;
    if (out->kind == 'W' && (delta > SNAPPY_INPUT_WHEEL_MAX || delta < -SNAPPY_INPUT_WHEEL_MAX)) {
        int32_t step = delta > 0 ? SNAPPY_INPUT_WHEEL_MAX : -SNAPPY_INPUT_WHEEL_MAX;
        out->value = (uint8_t)step;
        q->commands[q->tail].value = (uint8_t)(delta - step);
    } else q->tail = (q->tail + 1u) & (SNAPPY_INPUT_CAP - 1u);
    q->last_us = now; q->clock_valid = 1u; ++q->consumed;
    return 1;
}
#endif
