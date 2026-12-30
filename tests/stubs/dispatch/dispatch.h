#ifndef NT01_HOST_STUB_DISPATCH_H
#define NT01_HOST_STUB_DISPATCH_H

#include <stddef.h>

typedef void *dispatch_queue_t;

#define QOS_CLASS_USER_INTERACTIVE 0x21

static inline dispatch_queue_t dispatch_get_global_queue(long identifier, unsigned long flags)
{
    (void)identifier;
    (void)flags;
    return (dispatch_queue_t)0;
}

static inline void dispatch_apply_f(
    size_t iterations,
    dispatch_queue_t queue,
    void *context,
    void (*work)(void *, size_t))
{
    (void)queue;
    for (size_t i = 0; i < iterations; ++i) {
        work(context, i);
    }
}

#endif /* NT01_HOST_STUB_DISPATCH_H */
