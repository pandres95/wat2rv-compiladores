/* Test driver: call one exported function and print the raw result bits.
 *
 *   prog <export> <hex arg> <hex arg> ...
 *
 * Everything comes from argv (Spike's pk takes stdin). Values are uint32_t,
 * never C float: an f32 is just its 32 bits here. The compiler's .s file
 * provides the table wat_exports (see src/backend.rs).
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint32_t (*wat_fn)(uint32_t, uint32_t, uint32_t, uint32_t,
                           uint32_t, uint32_t, uint32_t, uint32_t);

struct wat_export {
    const char *name;
    wat_fn fn;
    uint32_t nparams;
    uint32_t has_result;
};

extern const struct wat_export wat_exports[];
extern const uint32_t wat_export_count;

static inline uint32_t read_instret(void) {
    uint32_t n;
    /* The build uses -march=rv32im, so allow the csr instruction just here. */
    __asm__ volatile(".option push\n.option arch, +zicsr\n"
                     "csrr %0, instret\n.option pop" : "=r"(n) : : "memory");
    return n;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s <export> [hex args...]\n", argv[0]);
        return 2;
    }
    const struct wat_export *e = NULL;
    for (uint32_t i = 0; i < wat_export_count; i++) {
        if (strcmp(wat_exports[i].name, argv[1]) == 0) {
            e = &wat_exports[i];
            break;
        }
    }
    if (e == NULL) {
        fprintf(stderr, "no export named '%s'\n", argv[1]);
        return 2;
    }
    if ((uint32_t)(argc - 2) != e->nparams) {
        fprintf(stderr, "'%s' takes %u arguments, got %d\n",
                e->name, e->nparams, argc - 2);
        return 2;
    }

    uint32_t a[8] = {0};            /* unused slots stay 0; extra args are harmless */
    for (int i = 0; i < argc - 2; i++)
        a[i] = (uint32_t)strtoul(argv[i + 2], NULL, 16);

    uint32_t before = read_instret();
    uint32_t r = e->fn(a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7]);
    uint32_t after = read_instret();

    if (e->has_result)
        printf("result=0x%08x\n", (unsigned)r);
    else
        printf("result=none\n");
    printf("instret=%u\n", (unsigned)(after - before));
    return 0;
}
