/* Prototypes missing from NAS IS (is.c / isswpf.c). Without them clang >= 16
   errors out, and with -Wno-error timer_read() would be implicitly int,
   which returns garbage from %eax instead of the double in %xmm0. */
void   timer_clear(int);
void   timer_start(int);
void   timer_stop(int);
double timer_read(int);
void   c_print_results(char *name, char cls, int n1, int n2, int n3, int niter,
                       double t, double mops, char *optype,
                       int passed_verification, char *npbversion,
                       char *compiletime, char *cc, char *clink, char *c_lib,
                       char *c_inc, char *cflags, char *clinkflags, char *rand);
