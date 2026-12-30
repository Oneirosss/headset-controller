/*
 * Headset Controller - voice denoiser (LADSPA, mono, 48 kHz).
 *
 * Wraps the system librnnoise (recurrent neural network) and adds what a voice chain needs on top of it:
 *   - "Reduction (dB)":     how far the noise is pushed down (a bit of residue sounds more natural)
 *   - "Voice Gate (%)":     mutes the pauses when the network's speech probability is below this value
 *   - "Gate Hold (ms)":     keeps the gate open after speech, so word endings are not cut
 *   - "Near Voice (dB)":    the gate only opens for sound at least this loud. The network cannot tell people
 *                           apart, but whoever is at the microphone arrives much louder than everyone else
 * RNNoise scores each frame before outputting it, so the gate is already open when a word begins.
 * Total latency: 30 ms (10 ms of buffering + 20 ms inside RNNoise 0.2).
 *
 * Build: see build.sh. The LADSPA ABI declarations are inlined: only librnnoise is needed.
 */
#include <math.h>
#include <rnnoise.h>
#include <stdlib.h>
#include <string.h>

/* ---- minimal LADSPA 1.1 ABI ---- */
typedef float LADSPA_Data;
typedef void *LADSPA_Handle;
typedef struct { int HintDescriptor; LADSPA_Data LowerBound, UpperBound; } LADSPA_PortRangeHint;
typedef struct _LADSPA_Descriptor {
    unsigned long UniqueID;
    const char *Label;
    int Properties;
    const char *Name, *Maker, *Copyright;
    unsigned long PortCount;
    const int *PortDescriptors;
    const char *const *PortNames;
    const LADSPA_PortRangeHint *PortRangeHints;
    void *ImplementationData;
    LADSPA_Handle (*instantiate)(const struct _LADSPA_Descriptor *, unsigned long);
    void (*connect_port)(LADSPA_Handle, unsigned long, LADSPA_Data *);
    void (*activate)(LADSPA_Handle);
    void (*run)(LADSPA_Handle, unsigned long);
    void (*run_adding)(LADSPA_Handle, unsigned long);
    void (*set_run_adding_gain)(LADSPA_Handle, LADSPA_Data);
    void (*deactivate)(LADSPA_Handle);
    void (*cleanup)(LADSPA_Handle);
} LADSPA_Descriptor;
enum { P_INPUT = 1, P_OUTPUT = 2, P_CONTROL = 4, P_AUDIO = 8 };
enum { H_BELOW = 1, H_ABOVE = 2, H_DEF_MIN = 0x40, H_DEF_MID = 0xC0, H_DEF_HIGH = 0x100, H_DEF_MAX = 0x140 };

#define FRAME 480             /* RNNoise frame: 10 ms at 48 kHz */
#define RNN_DELAY (2 * FRAME) /* delay between RNNoise input and output */
#define DRY_LEN (RNN_DELAY + FRAME)
#define GATE_FLOOR 0.01f      /* closed gate: -40 dB, no abrupt digital silence */
#define NEAR_OFF -70.0f       /* "Near Voice" at its minimum: disabled */
#define NEAR_KEEP 0.25f       /* once open, -6 dB is enough to stay open (soft syllables) */

enum { IN, OUT, REDUCTION, GATE, HOLD, NEAR, N_PORTS };

typedef struct {
    LADSPA_Data *port[N_PORTS];
    DenoiseState *rnn;
    float in[FRAME], out[FRAME];
    float dry[DRY_LEN];                  /* aligns the dry signal with the RNNoise output */
    int pos, hold_left;                  /* sample index in the frame / samples left with the gate open */
    float gain, power;                   /* gate gain / input power over the last ~20 ms */
} Voice;

static float control(const Voice *v, int p, float def, float lo, float hi) {
    float x = v->port[p] ? *v->port[p] : def;
    return x < lo ? lo : x > hi ? hi : x;
}

static void process_frame(Voice *v) {
    float wet[FRAME], x[FRAME];
    for (int i = 0; i < FRAME; i++) x[i] = v->in[i] * 32768.0f;
    const float speech = rnnoise_process_frame(v->rnn, wet, x) * 100.0f;

    memmove(v->dry, v->dry + FRAME, RNN_DELAY * sizeof(float));
    memcpy(v->dry + RNN_DELAY, v->in, sizeof(v->in));

    const float residue = powf(10.0f, -control(v, REDUCTION, 40.0f, 0.0f, 60.0f) / 20.0f);
    for (int i = 0; i < FRAME; i++) wet[i] = wet[i] / 32768.0f * (1.0f - residue) + v->dry[i] * residue;

    /* gate: the score and the input level are RNN_DELAY ahead of the audio */
    const float threshold = control(v, GATE, 0.0f, 0.0f, 99.0f);
    const float near_db = control(v, NEAR, NEAR_OFF, NEAR_OFF, -10.0f);
    float power = 0.0f;
    for (int i = 0; i < FRAME; i++) power += v->in[i] * v->in[i];
    v->power += (power / FRAME - v->power) * 0.6f;
    float near = near_db <= NEAR_OFF ? 0.0f : powf(10.0f, near_db / 10.0f);
    if (v->hold_left > 0) near *= NEAR_KEEP;
    const int always = threshold <= 0.0f && near <= 0.0f;
    if (always || (speech >= threshold && v->power >= near))
        v->hold_left = (int)(control(v, HOLD, 250.0f, 0.0f, 2000.0f) * 48.0f) + RNN_DELAY;
    else if (v->hold_left > 0)
        v->hold_left -= FRAME;
    const float target = v->hold_left > 0 ? 1.0f : GATE_FLOOR;
    const float coef = target > v->gain ? 1.0f / (48.0f * 3.0f) : 1.0f / (48.0f * 40.0f); /* 3 ms open, 40 ms close */

    for (int i = 0; i < FRAME; i++) {
        v->gain += (target - v->gain) * coef;
        v->out[i] = wet[i] * v->gain;
    }
}

static void run(LADSPA_Handle h, unsigned long n) {
    Voice *v = h;
    const float *in = v->port[IN];
    float *out = v->port[OUT];
    for (unsigned long i = 0; i < n; i++) {
        const float s = in[i];              /* in and out may be the same buffer */
        out[i] = v->out[v->pos];
        v->in[v->pos] = isfinite(s) ? s : 0.0f;
        if (++v->pos == FRAME) {
            process_frame(v);
            v->pos = 0;
        }
    }
}

static void activate(LADSPA_Handle h) {
    Voice *v = h;
    rnnoise_init(v->rnn, NULL);
    memset(v->in, 0, sizeof(v->in));
    memset(v->out, 0, sizeof(v->out));
    memset(v->dry, 0, sizeof(v->dry));
    v->pos = v->hold_left = 0;
    v->gain = 1.0f;
    v->power = 0.0f;
}

static LADSPA_Handle instantiate(const LADSPA_Descriptor *d, unsigned long rate) {
    (void)d;
    if (rate != 48000 || rnnoise_get_frame_size() != FRAME) return NULL;
    Voice *v = calloc(1, sizeof(Voice));
    if (!v) return NULL;
    if (!(v->rnn = rnnoise_create(NULL))) { free(v); return NULL; }
    activate(v);
    return v;
}

static void connect_port(LADSPA_Handle h, unsigned long p, LADSPA_Data *data) {
    if (p < N_PORTS) ((Voice *)h)->port[p] = data;
}

static void cleanup(LADSPA_Handle h) {
    rnnoise_destroy(((Voice *)h)->rnn);
    free(h);
}

static const int port_desc[N_PORTS] = {
    P_INPUT | P_AUDIO,   P_OUTPUT | P_AUDIO,  P_INPUT | P_CONTROL,
    P_INPUT | P_CONTROL, P_INPUT | P_CONTROL, P_INPUT | P_CONTROL,
};
static const char *const port_names[N_PORTS] = {
    "Input", "Output", "Reduction (dB)", "Voice Gate (%)", "Gate Hold (ms)", "Near Voice (dB)",
};
static const LADSPA_PortRangeHint port_hints[N_PORTS] = {
    {0, 0, 0}, {0, 0, 0},
    {H_BELOW | H_ABOVE | H_DEF_MAX, 0, 60}, {H_BELOW | H_ABOVE | H_DEF_MIN, 0, 99},
    {H_BELOW | H_ABOVE | H_DEF_MID, 0, 2000}, {H_BELOW | H_ABOVE | H_DEF_MIN, NEAR_OFF, -10},
};
static const LADSPA_Descriptor descriptor = {
    .UniqueID = 0x4843, .Label = "hc_voice_denoise", .Name = "Headset Controller Voice Denoiser",
    .Maker = "Headset Controller", .Copyright = "None", .PortCount = N_PORTS, .PortDescriptors = port_desc,
    .PortNames = port_names, .PortRangeHints = port_hints, .instantiate = instantiate,
    .connect_port = connect_port, .activate = activate, .run = run, .cleanup = cleanup,
};

__attribute__((visibility("default"))) const LADSPA_Descriptor *ladspa_descriptor(unsigned long i) {
    return i == 0 ? &descriptor : NULL;
}
