/*
 * Single-Instance Windows Audio Output Engine for SACD Studio v1.40
 * Supports:
 *   - WASAPI Shared (auto-resampling/mixing)
 *   - WASAPI Exclusive (event-driven bit-exact PCM 24-in-32 / 24-packed)
 *   - WASAPI DoP v1.1 (bit-exact DSD over PCM, volume locked at unity)
 *   - ASIO v2.x (64-bit COM STA thread, bit-exact DoP & PCM)
 */

#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#define COBJMACROS
#define INITGUID

#include <windows.h>
#include <initguid.h>
#include <objbase.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <functiondiscoverykeys_devpkey.h>
#include <propidl.h>
#include <avrt.h>
#include <ks.h>
#include <ksmedia.h>

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT
#endif

#ifndef AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
#define AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM 0x80000000u
#endif
#ifndef AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY
#define AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY 0x08000000u
#endif
#ifndef AUDCLNT_E_BUFFER_SIZE_NOT_ALIGNED
#define AUDCLNT_E_BUFFER_SIZE_NOT_ALIGNED ((HRESULT)0x88890019L)
#endif

/* =========================================================================
 * ASIO SDK 2.x 64-bit Binary-Compatible ABI Structures
 * ========================================================================= */
#pragma pack(push, 4)

typedef long ASIOBool;
typedef long ASIOError;
typedef double ASIOSampleRate;

enum {
    ASE_OK = 0,
    ASE_SUCCESS = 0x3f4847a0L
};

enum {
    ASIOSTInt16LSB   = 16,
    ASIOSTInt24LSB   = 17,
    ASIOSTInt32LSB   = 18,
    ASIOSTFloat32LSB = 19,
    ASIOSTFloat64LSB = 20,
    ASIOSTInt32LSB16 = 24,
    ASIOSTInt32LSB18 = 25,
    ASIOSTInt32LSB20 = 26,
    ASIOSTInt32LSB24 = 27
};

enum {
    kAsioSelectorSupported = 1,
    kAsioEngineVersion = 2,
    kAsioResetRequest = 3,
    kAsioBufferSizeChange = 4,
    kAsioResyncRequest = 5,
    kAsioLatenciesChanged = 6,
    kAsioSupportsTimeInfo = 7,
    kAsioSupportsTimeCode = 8
};

typedef struct ASIOClockSource {
    long index;
    long associatedChannel;
    long associatedGroup;
    ASIOBool isCurrentSource;
    char name[32];
} ASIOClockSource;

typedef struct ASIOChannelInfo {
    long channel;
    ASIOBool isInput;
    ASIOBool isActive;
    long channelGroup;
    long type;
    char name[32];
} ASIOChannelInfo;

typedef struct ASIOBufferInfo {
    ASIOBool isInput;
    long channelNum;
    void *buffers[2];
} ASIOBufferInfo;

typedef struct ASIOTime {
    long reserved[16];
} ASIOTime;

typedef struct ASIOCallbacks {
    void (*bufferSwitch)(long doubleBufferIndex, ASIOBool directProcess);
    void (*sampleRateDidChange)(ASIOSampleRate sRate);
    long (*asioMessage)(long selector, long value, void *message, double *opt);
    ASIOTime *(*bufferSwitchTimeInfo)(ASIOTime *params, long doubleBufferIndex, ASIOBool directProcess);
} ASIOCallbacks;

#pragma pack(pop)

typedef struct IASIO_Vtbl {
    HRESULT (STDMETHODCALLTYPE *QueryInterface)(void *This, REFIID riid, void **ppv);
    ULONG   (STDMETHODCALLTYPE *AddRef)(void *This);
    ULONG   (STDMETHODCALLTYPE *Release)(void *This);
    ASIOBool (STDMETHODCALLTYPE *init)(void *This, void *sysHandle);
    void    (STDMETHODCALLTYPE *getDriverName)(void *This, char *name);
    long    (STDMETHODCALLTYPE *getDriverVersion)(void *This);
    void    (STDMETHODCALLTYPE *getErrorMessage)(void *This, char *string);
    ASIOError (STDMETHODCALLTYPE *start)(void *This);
    ASIOError (STDMETHODCALLTYPE *stop)(void *This);
    ASIOError (STDMETHODCALLTYPE *getChannels)(void *This, long *numInput, long *numOutput);
    ASIOError (STDMETHODCALLTYPE *getLatencies)(void *This, long *inLat, long *outLat);
    ASIOError (STDMETHODCALLTYPE *getBufferSize)(void *This, long *minSz, long *maxSz, long *prefSz, long *gran);
    ASIOError (STDMETHODCALLTYPE *canSampleRate)(void *This, ASIOSampleRate sRate);
    ASIOError (STDMETHODCALLTYPE *getSampleRate)(void *This, ASIOSampleRate *sRate);
    ASIOError (STDMETHODCALLTYPE *setSampleRate)(void *This, ASIOSampleRate sRate);
    ASIOError (STDMETHODCALLTYPE *getClockSources)(void *This, ASIOClockSource *clocks, long *numSources);
    ASIOError (STDMETHODCALLTYPE *setClockSource)(void *This, long reference);
    ASIOError (STDMETHODCALLTYPE *getSamplePosition)(void *This, void *sPos, void *tStamp);
    ASIOError (STDMETHODCALLTYPE *getChannelInfo)(void *This, ASIOChannelInfo *info);
    ASIOError (STDMETHODCALLTYPE *createBuffers)(void *This, ASIOBufferInfo *infos, long numCh, long bufSz, ASIOCallbacks *cb);
    ASIOError (STDMETHODCALLTYPE *disposeBuffers)(void *This);
    ASIOError (STDMETHODCALLTYPE *controlPanel)(void *This);
    ASIOError (STDMETHODCALLTYPE *future)(void *This, long selector, void *opt);
    ASIOError (STDMETHODCALLTYPE *outputReady)(void *This);
} IASIO_Vtbl;

typedef struct IASIO_Obj {
    IASIO_Vtbl *lpVtbl;
} IASIO_Obj;

/* =========================================================================
 * Global Singleton Engine State & Thread-Safe Ring Buffer
 * ========================================================================= */
#define RING_CAP (2u * 1024u * 1024u)

typedef enum {
    BACKEND_NONE = 0,
    BACKEND_WASAPI = 1,
    BACKEND_ASIO = 2
} backend_kind_t;

typedef struct {
    CRITICAL_SECTION api_lock;
    CRITICAL_SECTION ring_lock;
    LONG locks_init;

    uint8_t *ring;
    size_t r_head;
    size_t r_tail;
    size_t r_used;

    volatile LONG stop_req;
    volatile LONG paused;
    volatile LONG eof_reached;
    volatile LONG finished;
    volatile LONG active;
    backend_kind_t backend;

    int sample_rate;
    int channels;
    int in_bytes_per_sample; /* bytes per sample written via audio_write */
    int in_is_float;
    int dev_bytes_per_sample;
    int dev_is_float;
    int dev_pack24_from_32;  /* input is 32-bit 24-in-32; output is 24-bit packed */
    int dev_conv16_from_32;  /* input is 32-bit int; output is 16-bit signed */
    int is_dop;
    uint32_t dop_phase;
    volatile float volume;
    volatile LONGLONG frames_played;
    volatile LONGLONG stream_gen;

    HANDLE thread_handle;
    HANDLE wasapi_stop_evt;

    /* WASAPI start params & ready handshake */
    HANDLE init_done_evt;
    int init_ok;
    char init_err[512];
    char dev_id_utf8[512];
    int req_exclusive;
    int req_bits;
    int req_valid_bits;
    int dev_conv_f32_from_32;

    /* ASIO runtime state */
    IASIO_Obj *asio_drv;
    ASIOBufferInfo asio_bufs[8];
    long asio_types[8];
    long asio_pref_size;
    int asio_use_channels;
    ASIOCallbacks asio_cbs;
    HANDLE asio_stop_evt;
    uint8_t *asio_scratch;
    size_t asio_scratch_cap;
} engine_t;

static engine_t g_eng;

static void ensure_locks(void) {
    if (InterlockedCompareExchange(&g_eng.locks_init, 1, 0) == 0) {
        InitializeCriticalSection(&g_eng.api_lock);
        InitializeCriticalSection(&g_eng.ring_lock);
        g_eng.volume = 1.0f;
    }
}

BOOL WINAPI DllMain(HINSTANCE hinst, DWORD reason, LPVOID reserved) {
    (void)hinst;
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        ensure_locks();
    }
    return TRUE;
}

static void set_err(char *buf, int cap, const char *msg) {
    if (!buf || cap <= 0) return;
    snprintf(buf, (size_t)cap, "%s", msg ? msg : "Unknown audio error");
}

static void ring_reset(void) {
    EnterCriticalSection(&g_eng.ring_lock);
    if (!g_eng.ring) {
        g_eng.ring = (uint8_t *)malloc(RING_CAP);
    }
    g_eng.r_head = 0;
    g_eng.r_tail = 0;
    g_eng.r_used = 0;
    LeaveCriticalSection(&g_eng.ring_lock);
}

static size_t ring_push(const uint8_t *data, size_t n) {
    size_t space, first, second;
    size_t frame_sz = (size_t)g_eng.channels * (size_t)g_eng.in_bytes_per_sample;
    EnterCriticalSection(&g_eng.ring_lock);
    if (!g_eng.ring) {
        LeaveCriticalSection(&g_eng.ring_lock);
        return 0;
    }
    space = RING_CAP - g_eng.r_used;
    if (n > space) n = space;
    if (frame_sz > 0) n = (n / frame_sz) * frame_sz;
    if (n > 0) {
        first = RING_CAP - g_eng.r_head;
        if (first > n) first = n;
        memcpy(g_eng.ring + g_eng.r_head, data, first);
        second = n - first;
        if (second > 0) {
            memcpy(g_eng.ring, data + first, second);
        }
        g_eng.r_head = (g_eng.r_head + n) % RING_CAP;
        g_eng.r_used += n;
    }
    LeaveCriticalSection(&g_eng.ring_lock);
    return n;
}

static size_t ring_pop(uint8_t *dst, size_t n) {
    size_t avail, first, second;
    size_t frame_sz = (size_t)g_eng.channels * (size_t)g_eng.in_bytes_per_sample;
    EnterCriticalSection(&g_eng.ring_lock);
    if (!g_eng.ring) {
        LeaveCriticalSection(&g_eng.ring_lock);
        return 0;
    }
    avail = g_eng.r_used;
    if (n > avail) n = avail;
    if (frame_sz > 0) n = (n / frame_sz) * frame_sz;
    if (n > 0) {
        first = RING_CAP - g_eng.r_tail;
        if (first > n) first = n;
        memcpy(dst, g_eng.ring + g_eng.r_tail, first);
        second = n - first;
        if (second > 0) {
            memcpy(dst + first, g_eng.ring, second);
        }
        g_eng.r_tail = (g_eng.r_tail + n) % RING_CAP;
        g_eng.r_used -= n;
    }
    LeaveCriticalSection(&g_eng.ring_lock);
    return n;
}

static size_t ring_available(void) {
    size_t u;
    EnterCriticalSection(&g_eng.ring_lock);
    u = g_eng.r_used;
    LeaveCriticalSection(&g_eng.ring_lock);
    return u;
}

/* Fill DoP-safe DSD64 idle silence (0x69 bytes -> continuous alternating 0x05/0xFA markers) or zero PCM */
static void fill_silence(uint8_t *dst, size_t n_frames, int channels, int bytes_per_sample, int is_dop, int dev_pack24) {
    if (!is_dop) {
        memset(dst, 0, n_frames * (size_t)channels * (size_t)bytes_per_sample);
        return;
    }
    size_t i, c;
    uint8_t *p = dst;
    for (i = 0; i < n_frames; ++i) {
        uint8_t marker = (g_eng.dop_phase & 1u) ? 0xFAu : 0x05u;
        g_eng.dop_phase ^= 1u;
        for (c = 0; c < (size_t)channels; ++c) {
            if (dev_pack24) {
                p[0] = 0x69u;
                p[1] = 0x69u;
                p[2] = marker;
                p += 3;
            } else {
                p[0] = 0x00u;
                p[1] = 0x69u;
                p[2] = 0x69u;
                p[3] = marker;
                p += 4;
            }
        }
    }
}

/* Scale non-DoP PCM buffer in-place by volume, or pack 32->24 / 32->16 when needed */
static void render_convert_frames(
    const uint8_t *src,
    uint8_t *dst,
    size_t valid_frames
) {
    size_t total_samples = valid_frames * (size_t)g_eng.channels;
    float vol = g_eng.is_dop ? 1.0f : g_eng.volume;
    if (vol < 0.0f) vol = 0.0f;
    if (vol > 1.0f) vol = 1.0f;

    if (g_eng.dev_pack24_from_32) {
        /* Input is int32 little-endian [b0, b1, b2, b3]; take top 24 bits [b1, b2, b3] */
        size_t i;
        if (g_eng.is_dop || vol >= 0.999f) {
            for (i = 0; i < total_samples; ++i) {
                const uint8_t *sp = src + i * 4;
                uint8_t *dp = dst + i * 3;
                dp[0] = sp[1];
                dp[1] = sp[2];
                dp[2] = sp[3];
            }
        } else {
            for (i = 0; i < total_samples; ++i) {
                int32_t s;
                memcpy(&s, src + i * 4, 4);
                double scaled = (double)s * (double)vol;
                int32_t q = (int32_t)scaled;
                dst[i * 3 + 0] = (uint8_t)((q >> 8) & 0xFF);
                dst[i * 3 + 1] = (uint8_t)((q >> 16) & 0xFF);
                dst[i * 3 + 2] = (uint8_t)((q >> 24) & 0xFF);
            }
        }
        return;
    }

    if (g_eng.dev_conv16_from_32) {
        size_t i;
        int16_t *d16 = (int16_t *)dst;
        for (i = 0; i < total_samples; ++i) {
            int32_t s;
            memcpy(&s, src + i * 4, 4);
            double scaled = (double)s * (double)vol;
            d16[i] = (int16_t)(((int32_t)scaled) >> 16);
        }
        return;
    }

    if (g_eng.dev_conv_f32_from_32) {
        size_t i;
        float *df = (float *)dst;
        for (i = 0; i < total_samples; ++i) {
            int32_t s;
            memcpy(&s, src + i * 4, 4);
            df[i] = (float)(((double)s / 2147483648.0) * (double)vol);
        }
        return;
    }

    /* Direct matching sample width */
    size_t n_bytes = total_samples * (size_t)g_eng.in_bytes_per_sample;
    if (g_eng.is_dop || vol >= 0.999f) {
        memcpy(dst, src, n_bytes);
    } else if (g_eng.in_is_float && g_eng.in_bytes_per_sample == 4) {
        const float *sf = (const float *)src;
        float *df = (float *)dst;
        size_t i;
        for (i = 0; i < total_samples; ++i) df[i] = sf[i] * vol;
    } else if (!g_eng.in_is_float && g_eng.in_bytes_per_sample == 4) {
        const int32_t *si = (const int32_t *)src;
        int32_t *di = (int32_t *)dst;
        size_t i;
        for (i = 0; i < total_samples; ++i) di[i] = (int32_t)((double)si[i] * (double)vol);
    } else if (!g_eng.in_is_float && g_eng.in_bytes_per_sample == 2) {
        const int16_t *si = (const int16_t *)src;
        int16_t *di = (int16_t *)dst;
        size_t i;
        for (i = 0; i < total_samples; ++i) di[i] = (int16_t)((double)si[i] * (double)vol);
    } else {
        memcpy(dst, src, n_bytes);
    }
}

/* JSON string escaper */
static void append_json_escaped(char **p, char *end, const char *s) {
    const unsigned char *u = (const unsigned char *)(s ? s : "");
    if (*p < end) *(*p)++ = '"';
    while (*u && *p + 6 < end) {
        if (*u == '"' || *u == '\\') {
            *(*p)++ = '\\';
            *(*p)++ = (char)*u;
        } else if (*u < 0x20) {
            *(*p)++ = ' ';
        } else {
            *(*p)++ = (char)*u;
        }
        ++u;
    }
    if (*p < end) *(*p)++ = '"';
}

/* =========================================================================
 * Device Enumeration: WASAPI & ASIO
 * ========================================================================= */
EXPORT int audio_list_wasapi_devices(char *out_json, int out_size) {
    HRESULT hr, hr_com;
    IMMDeviceEnumerator *enumerator = NULL;
    IMMDeviceCollection *col = NULL;
    UINT count = 0, i = 0;
    int first = 1;
    char *p, *end;

    if (!out_json || out_size < 4) return -1;
    out_json[0] = '[';
    out_json[1] = ']';
    out_json[2] = '\0';

    hr_com = CoInitializeEx(NULL, COINIT_MULTITHREADED);
    int did_init = (hr_com == S_OK || hr_com == S_FALSE);

    hr = CoCreateInstance(&CLSID_MMDeviceEnumerator, NULL, CLSCTX_ALL, &IID_IMMDeviceEnumerator, (void **)&enumerator);
    if (FAILED(hr) || !enumerator) {
        if (did_init) CoUninitialize();
        return 0;
    }

    hr = IMMDeviceEnumerator_EnumAudioEndpoints(enumerator, eRender, DEVICE_STATE_ACTIVE, &col);
    if (FAILED(hr) || !col) {
        IMMDeviceEnumerator_Release(enumerator);
        if (did_init) CoUninitialize();
        return 0;
    }

    IMMDeviceCollection_GetCount(col, &count);
    p = out_json;
    end = out_json + out_size - 2;
    *p++ = '[';

    for (i = 0; i < count; ++i) {
        IMMDevice *dev = NULL;
        LPWSTR wid = NULL;
        IPropertyStore *props = NULL;
        PROPVARIANT pv;
        char id_utf8[512] = "";
        char name_utf8[512] = "Audio Device";

        if (FAILED(IMMDeviceCollection_Item(col, i, &dev)) || !dev) continue;
        if (SUCCEEDED(IMMDevice_GetId(dev, &wid)) && wid) {
            WideCharToMultiByte(CP_UTF8, 0, wid, -1, id_utf8, sizeof(id_utf8), NULL, NULL);
            CoTaskMemFree(wid);
        }
        PropVariantInit(&pv);
        if (SUCCEEDED(IMMDevice_OpenPropertyStore(dev, STGM_READ, &props)) && props) {
            if (SUCCEEDED(IPropertyStore_GetValue(props, &PKEY_Device_FriendlyName, &pv)) && pv.vt == VT_LPWSTR && pv.pwszVal) {
                WideCharToMultiByte(CP_UTF8, 0, pv.pwszVal, -1, name_utf8, sizeof(name_utf8), NULL, NULL);
            }
            PropVariantClear(&pv);
            IPropertyStore_Release(props);
        }
        IMMDevice_Release(dev);

        if ((size_t)(end - p) > 100) {
            if (!first && p < end) *p++ = ',';
            first = 0;
            p += snprintf(p, (size_t)(end - p), "{\"id\":");
            append_json_escaped(&p, end, id_utf8);
            p += snprintf(p, (size_t)(end - p), ",\"name\":");
            append_json_escaped(&p, end, name_utf8);
            if (p < end) *p++ = '}';
        }
    }
    *p++ = ']';
    *p = '\0';

    IMMDeviceCollection_Release(col);
    IMMDeviceEnumerator_Release(enumerator);
    if (did_init) CoUninitialize();
    return (int)count;
}

EXPORT int audio_list_asio_drivers(char *out_json, int out_size) {
    HKEY hAsio = NULL;
    DWORD idx = 0;
    int count = 0;
    int first = 1;
    char *p, *end;

    if (!out_json || out_size < 4) return -1;
    out_json[0] = '[';
    out_json[1] = ']';
    out_json[2] = '\0';

    if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, L"SOFTWARE\\ASIO", 0, KEY_READ | KEY_WOW64_64KEY, &hAsio) != ERROR_SUCCESS) {
        return 0;
    }

    p = out_json;
    end = out_json + out_size - 2;
    *p++ = '[';

    for (idx = 0;; ++idx) {
        WCHAR subname[256];
        DWORD sublen = 256;
        HKEY hSub = NULL;
        WCHAR wclsid[128] = L"";
        WCHAR wdesc[256] = L"";
        DWORD sz = 0, type = 0;
        char id_utf8[256] = "";
        char name_utf8[512] = "";

        if (RegEnumKeyExW(hAsio, idx, subname, &sublen, NULL, NULL, NULL, NULL) != ERROR_SUCCESS) {
            break;
        }
        if (RegOpenKeyExW(hAsio, subname, 0, KEY_READ | KEY_WOW64_64KEY, &hSub) != ERROR_SUCCESS) {
            continue;
        }
        sz = sizeof(wclsid);
        if (RegQueryValueExW(hSub, L"CLSID", NULL, &type, (LPBYTE)wclsid, &sz) == ERROR_SUCCESS) {
            WideCharToMultiByte(CP_UTF8, 0, wclsid, -1, id_utf8, sizeof(id_utf8), NULL, NULL);
        }
        sz = sizeof(wdesc);
        if (RegQueryValueExW(hSub, L"Description", NULL, &type, (LPBYTE)wdesc, &sz) == ERROR_SUCCESS && wdesc[0]) {
            WideCharToMultiByte(CP_UTF8, 0, wdesc, -1, name_utf8, sizeof(name_utf8), NULL, NULL);
        } else {
            WideCharToMultiByte(CP_UTF8, 0, subname, -1, name_utf8, sizeof(name_utf8), NULL, NULL);
        }
        RegCloseKey(hSub);

        if (id_utf8[0] && (size_t)(end - p) > 100) {
            if (!first && p < end) *p++ = ',';
            first = 0;
            p += snprintf(p, (size_t)(end - p), "{\"id\":");
            append_json_escaped(&p, end, id_utf8);
            p += snprintf(p, (size_t)(end - p), ",\"name\":");
            append_json_escaped(&p, end, name_utf8);
            if (p < end) *p++ = '}';
            ++count;
        }
    }

    *p++ = ']';
    *p = '\0';
    RegCloseKey(hAsio);
    return count;
}

/* =========================================================================
 * WASAPI Render Thread
 * ========================================================================= */
static const GUID SACD_KSDATAFORMAT_SUBTYPE_PCM =
    {0x00000001u, 0x0000u, 0x0010u, {0x80u, 0x00u, 0x00u, 0xaau, 0x00u, 0x38u, 0x9bu, 0x71u}};
static const GUID SACD_KSDATAFORMAT_SUBTYPE_IEEE_FLOAT =
    {0x00000003u, 0x0000u, 0x0010u, {0x80u, 0x00u, 0x00u, 0xaau, 0x00u, 0x38u, 0x9bu, 0x71u}};

static void build_wfx(WAVEFORMATEXTENSIBLE *wfx, int sr, int ch, int bits, int valid_bits, int is_float) {
    memset(wfx, 0, sizeof(*wfx));
    wfx->Format.wFormatTag = WAVE_FORMAT_EXTENSIBLE;
    wfx->Format.nChannels = (WORD)ch;
    wfx->Format.nSamplesPerSec = (DWORD)sr;
    wfx->Format.wBitsPerSample = (WORD)bits;
    wfx->Format.nBlockAlign = (WORD)(ch * (bits / 8));
    wfx->Format.nAvgBytesPerSec = (DWORD)sr * wfx->Format.nBlockAlign;
    wfx->Format.cbSize = sizeof(WAVEFORMATEXTENSIBLE) - sizeof(WAVEFORMATEX);
    wfx->Samples.wValidBitsPerSample = (WORD)valid_bits;
    wfx->dwChannelMask = (ch == 1) ? SPEAKER_FRONT_CENTER : (SPEAKER_FRONT_LEFT | SPEAKER_FRONT_RIGHT);
    wfx->SubFormat = is_float ? SACD_KSDATAFORMAT_SUBTYPE_IEEE_FLOAT : SACD_KSDATAFORMAT_SUBTYPE_PCM;
}

static DWORD WINAPI wasapi_thread_proc(LPVOID arg) {
    (void)arg;
    HRESULT hr;
    IMMDeviceEnumerator *enumerator = NULL;
    IMMDevice *device = NULL;
    IAudioClient *client = NULL;
    IAudioRenderClient *render = NULL;
    HANDLE audio_evt = NULL;
    HANDLE mmcss = NULL;
    DWORD task_idx = 0;
    UINT32 buf_frames = 0;
    REFERENCE_TIME hns_period = 0;
    WAVEFORMATEXTENSIBLE wfx;
    uint8_t *scratch = NULL;
    size_t scratch_cap = 0;

    CoInitializeEx(NULL, COINIT_MULTITHREADED);

    hr = CoCreateInstance(&CLSID_MMDeviceEnumerator, NULL, CLSCTX_ALL, &IID_IMMDeviceEnumerator, (void **)&enumerator);
    if (FAILED(hr) || !enumerator) {
        set_err(g_eng.init_err, sizeof(g_eng.init_err), "MMDeviceEnumerator init failed.");
        goto fail;
    }

    if (g_eng.dev_id_utf8[0]) {
        WCHAR wid[512];
        MultiByteToWideChar(CP_UTF8, 0, g_eng.dev_id_utf8, -1, wid, 512);
        hr = IMMDeviceEnumerator_GetDevice(enumerator, wid, &device);
    } else {
        hr = IMMDeviceEnumerator_GetDefaultAudioEndpoint(enumerator, eRender, eMultimedia, &device);
    }
    if (FAILED(hr) || !device) {
        set_err(g_eng.init_err, sizeof(g_eng.init_err), "Selected audio endpoint not available.");
        goto fail;
    }

    hr = IMMDevice_Activate(device, &IID_IAudioClient, CLSCTX_ALL, NULL, (void **)&client);
    if (FAILED(hr) || !client) {
        set_err(g_eng.init_err, sizeof(g_eng.init_err), "IAudioClient activation failed.");
        goto fail;
    }

    g_eng.dev_pack24_from_32 = 0;
    g_eng.dev_conv16_from_32 = 0;
    g_eng.dev_conv_f32_from_32 = 0;
    g_eng.dev_bytes_per_sample = g_eng.req_bits / 8;
    g_eng.dev_is_float = g_eng.in_is_float;

    if (!g_eng.req_exclusive) {
        /* WASAPI Shared Mode with OS SRC/Mix */
        hns_period = 400000; /* 40 ms */
        DWORD flags = AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY;
        hr = E_FAIL;
        if (g_eng.in_bytes_per_sample == 4 && !g_eng.in_is_float && !g_eng.is_dop) {
            /* Attempt 1 (Preferred Windows Shared Mode): 32-bit IEEE Float */
            build_wfx(&wfx, g_eng.sample_rate, g_eng.channels, 32, 32, 1);
            g_eng.dev_conv_f32_from_32 = 1;
            g_eng.dev_bytes_per_sample = 4;
            g_eng.dev_is_float = 1;
            hr = IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_SHARED, flags, hns_period, 0, &wfx.Format, NULL);
        }
        if (FAILED(hr)) {
            /* Attempt 2: 32-bit PCM int (24-valid), always re-activating IAudioClient after failed Initialize */
            if (g_eng.dev_conv_f32_from_32) {
                g_eng.dev_conv_f32_from_32 = 0;
                g_eng.dev_bytes_per_sample = g_eng.req_bits / 8;
                g_eng.dev_is_float = g_eng.in_is_float;
                IAudioClient_Release(client);
                client = NULL;
                hr = IMMDevice_Activate(device, &IID_IAudioClient, CLSCTX_ALL, NULL, (void **)&client);
                if (FAILED(hr) || !client) {
                    set_err(g_eng.init_err, sizeof(g_eng.init_err), "IAudioClient re-activation failed.");
                    goto fail;
                }
            }
            build_wfx(&wfx, g_eng.sample_rate, g_eng.channels, g_eng.req_bits, g_eng.req_valid_bits, g_eng.in_is_float);
            hr = IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_SHARED, flags, hns_period, 0, &wfx.Format, NULL);
        }
        if (FAILED(hr) && g_eng.in_bytes_per_sample == 4 && !g_eng.is_dop) {
            /* Attempt 3: 16-bit PCM shared with AUTOCONVERTPCM after fresh re-activation */
            IAudioClient_Release(client);
            client = NULL;
            hr = IMMDevice_Activate(device, &IID_IAudioClient, CLSCTX_ALL, NULL, (void **)&client);
            if (FAILED(hr) || !client) {
                set_err(g_eng.init_err, sizeof(g_eng.init_err), "IAudioClient re-activation failed.");
                goto fail;
            }
            build_wfx(&wfx, g_eng.sample_rate, g_eng.channels, 16, 16, 0);
            g_eng.dev_conv_f32_from_32 = 0;
            g_eng.dev_conv16_from_32 = 1;
            g_eng.dev_bytes_per_sample = 2;
            g_eng.dev_is_float = 0;
            hr = IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_SHARED, flags, hns_period, 0, &wfx.Format, NULL);
        }
        if (FAILED(hr)) {
            snprintf(g_eng.init_err, sizeof(g_eng.init_err), "WASAPI Shared init failed (0x%08lX).", (unsigned long)hr);
            goto fail;
        }
    } else {
        /* WASAPI Exclusive Mode (bit-exact PCM / DoP) */
        REFERENCE_TIME def_per = 0, min_per = 0, orig_hns = 0;
        IAudioClient_GetDevicePeriod(client, &def_per, &min_per);
        hns_period = def_per > 100000 ? def_per : 100000; /* >= 10 ms */
        if (hns_period > 400000) hns_period = 400000;
        orig_hns = hns_period;

        /* Attempt 1: 32-bit container with 24 valid bits */
        build_wfx(&wfx, g_eng.sample_rate, g_eng.channels, 32, 24, 0);
        hr = IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_EXCLUSIVE, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, hns_period, hns_period, &wfx.Format, NULL);
        if (hr == AUDCLNT_E_BUFFER_SIZE_NOT_ALIGNED) {
            UINT32 aligned = 0;
            IAudioClient_GetBufferSize(client, &aligned);
            IAudioClient_Release(client);
            client = NULL;
            hr = IMMDevice_Activate(device, &IID_IAudioClient, CLSCTX_ALL, NULL, (void **)&client);
            if (FAILED(hr) || !client) {
                set_err(g_eng.init_err, sizeof(g_eng.init_err), "IAudioClient re-activation failed.");
                goto fail;
            }
            hns_period = (REFERENCE_TIME)((10000000.0 * aligned / (double)g_eng.sample_rate) + 0.5);
            hr = IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_EXCLUSIVE, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, hns_period, hns_period, &wfx.Format, NULL);
        }
        if (FAILED(hr)) {
            /* Attempt 1b: 32-bit container with 32 valid bits */
            IAudioClient_Release(client);
            client = NULL;
            hr = IMMDevice_Activate(device, &IID_IAudioClient, CLSCTX_ALL, NULL, (void **)&client);
            if (FAILED(hr) || !client) {
                set_err(g_eng.init_err, sizeof(g_eng.init_err), "IAudioClient re-activation failed.");
                goto fail;
            }
            hns_period = orig_hns;
            build_wfx(&wfx, g_eng.sample_rate, g_eng.channels, 32, 32, 0);
            hr = IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_EXCLUSIVE, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, hns_period, hns_period, &wfx.Format, NULL);
            if (hr == AUDCLNT_E_BUFFER_SIZE_NOT_ALIGNED) {
                UINT32 aligned = 0;
                IAudioClient_GetBufferSize(client, &aligned);
                IAudioClient_Release(client);
                client = NULL;
                hr = IMMDevice_Activate(device, &IID_IAudioClient, CLSCTX_ALL, NULL, (void **)&client);
                if (FAILED(hr) || !client) {
                    set_err(g_eng.init_err, sizeof(g_eng.init_err), "IAudioClient re-activation failed.");
                    goto fail;
                }
                hns_period = (REFERENCE_TIME)((10000000.0 * aligned / (double)g_eng.sample_rate) + 0.5);
                hr = IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_EXCLUSIVE, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, hns_period, hns_period, &wfx.Format, NULL);
            }
        }
        if (FAILED(hr)) {
            /* Attempt 2: 24-bit packed container (required by many XMOS/Amanero USB DACs for DoP!) */
            IAudioClient_Release(client);
            client = NULL;
            hr = IMMDevice_Activate(device, &IID_IAudioClient, CLSCTX_ALL, NULL, (void **)&client);
            if (FAILED(hr) || !client) {
                set_err(g_eng.init_err, sizeof(g_eng.init_err), "IAudioClient re-activation failed.");
                goto fail;
            }
            hns_period = orig_hns;
            build_wfx(&wfx, g_eng.sample_rate, g_eng.channels, 24, 24, 0);
            g_eng.dev_pack24_from_32 = 1;
            g_eng.dev_bytes_per_sample = 3;
            hr = IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_EXCLUSIVE, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, hns_period, hns_period, &wfx.Format, NULL);
            if (hr == AUDCLNT_E_BUFFER_SIZE_NOT_ALIGNED) {
                UINT32 aligned = 0;
                IAudioClient_GetBufferSize(client, &aligned);
                IAudioClient_Release(client);
                client = NULL;
                hr = IMMDevice_Activate(device, &IID_IAudioClient, CLSCTX_ALL, NULL, (void **)&client);
                if (FAILED(hr) || !client) {
                    set_err(g_eng.init_err, sizeof(g_eng.init_err), "IAudioClient re-activation failed.");
                    goto fail;
                }
                hns_period = (REFERENCE_TIME)((10000000.0 * aligned / (double)g_eng.sample_rate) + 0.5);
                hr = IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_EXCLUSIVE, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, hns_period, hns_period, &wfx.Format, NULL);
            }
        }
        if (FAILED(hr) && !g_eng.is_dop) {
            /* Attempt 3 (PCM only): 16-bit fallback */
            IAudioClient_Release(client);
            client = NULL;
            hr = IMMDevice_Activate(device, &IID_IAudioClient, CLSCTX_ALL, NULL, (void **)&client);
            if (FAILED(hr) || !client) {
                set_err(g_eng.init_err, sizeof(g_eng.init_err), "IAudioClient re-activation failed.");
                goto fail;
            }
            hns_period = orig_hns;
            build_wfx(&wfx, g_eng.sample_rate, g_eng.channels, 16, 16, 0);
            g_eng.dev_pack24_from_32 = 0;
            g_eng.dev_conv16_from_32 = 1;
            g_eng.dev_bytes_per_sample = 2;
            hr = IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_EXCLUSIVE, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, hns_period, hns_period, &wfx.Format, NULL);
            if (hr == AUDCLNT_E_BUFFER_SIZE_NOT_ALIGNED) {
                UINT32 aligned = 0;
                IAudioClient_GetBufferSize(client, &aligned);
                IAudioClient_Release(client);
                client = NULL;
                hr = IMMDevice_Activate(device, &IID_IAudioClient, CLSCTX_ALL, NULL, (void **)&client);
                if (FAILED(hr) || !client) {
                    set_err(g_eng.init_err, sizeof(g_eng.init_err), "IAudioClient re-activation failed.");
                    goto fail;
                }
                hns_period = (REFERENCE_TIME)((10000000.0 * aligned / (double)g_eng.sample_rate) + 0.5);
                hr = IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_EXCLUSIVE, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, hns_period, hns_period, &wfx.Format, NULL);
            }
        }
        if (FAILED(hr)) {
            snprintf(
                g_eng.init_err,
                sizeof(g_eng.init_err),
                "WASAPI Exclusive %s @ %d Hz rejected by device (0x%08lX).",
                g_eng.is_dop ? "DoP" : "PCM",
                g_eng.sample_rate,
                (unsigned long)hr
            );
            goto fail;
        }
    }

    audio_evt = CreateEventW(NULL, FALSE, FALSE, NULL);
    if (!audio_evt) {
        set_err(g_eng.init_err, sizeof(g_eng.init_err), "CreateEvent failed.");
        goto fail;
    }
    hr = IAudioClient_SetEventHandle(client, audio_evt);
    if (FAILED(hr)) {
        snprintf(g_eng.init_err, sizeof(g_eng.init_err), "SetEventHandle failed (0x%08lX).", (unsigned long)hr);
        goto fail;
    }

    hr = IAudioClient_GetBufferSize(client, &buf_frames);
    if (FAILED(hr) || buf_frames == 0) {
        set_err(g_eng.init_err, sizeof(g_eng.init_err), "GetBufferSize failed.");
        goto fail;
    }

    hr = IAudioClient_GetService(client, &IID_IAudioRenderClient, (void **)&render);
    if (FAILED(hr) || !render) {
        set_err(g_eng.init_err, sizeof(g_eng.init_err), "GetService(IAudioRenderClient) failed.");
        goto fail;
    }

    /* Prime initial zero/idle buffer */
    {
        BYTE *data_ptr = NULL;
        if (SUCCEEDED(IAudioRenderClient_GetBuffer(render, buf_frames, &data_ptr)) && data_ptr) {
            fill_silence(data_ptr, buf_frames, g_eng.channels, g_eng.dev_bytes_per_sample, g_eng.is_dop, g_eng.dev_pack24_from_32);
            IAudioRenderClient_ReleaseBuffer(render, buf_frames, 0);
        }
    }

    mmcss = AvSetMmThreadCharacteristicsW(L"Pro Audio", &task_idx);

    scratch_cap = (size_t)buf_frames * (size_t)g_eng.channels * (size_t)g_eng.in_bytes_per_sample;
    scratch = (uint8_t *)malloc(scratch_cap ? scratch_cap : 4096);

    hr = IAudioClient_Start(client);
    if (FAILED(hr)) {
        snprintf(g_eng.init_err, sizeof(g_eng.init_err), "IAudioClient::Start failed (0x%08lX).", (unsigned long)hr);
        goto fail;
    }

    g_eng.init_ok = 1;
    SetEvent(g_eng.init_done_evt);

    while (!InterlockedCompareExchange(&g_eng.stop_req, 0, 0)) {
        DWORD wr;
        if (g_eng.wasapi_stop_evt) {
            HANDLE wh[2] = { g_eng.wasapi_stop_evt, audio_evt };
            wr = WaitForMultipleObjects(2, wh, FALSE, 250);
            if (InterlockedCompareExchange(&g_eng.stop_req, 0, 0)) break;
            if (wr == WAIT_OBJECT_0) break;
            if (wr != WAIT_OBJECT_0 + 1 && wr != WAIT_TIMEOUT) break;
        } else {
            wr = WaitForSingleObject(audio_evt, 250);
            if (InterlockedCompareExchange(&g_eng.stop_req, 0, 0)) break;
            if (wr != WAIT_OBJECT_0 && wr != WAIT_TIMEOUT) break;
        }

        UINT32 pad = 0;
        UINT32 avail_frames = buf_frames;
        if (!g_eng.req_exclusive) {
            if (FAILED(IAudioClient_GetCurrentPadding(client, &pad))) break;
            if (pad >= buf_frames) continue;
            avail_frames = buf_frames - pad;
        }
        if (avail_frames == 0) continue;

        BYTE *dst = NULL;
        hr = IAudioRenderClient_GetBuffer(render, avail_frames, &dst);
        if (FAILED(hr) || !dst) {
            if (hr == AUDCLNT_E_DEVICE_INVALIDATED) break;
            continue;
        }

        if (InterlockedCompareExchange(&g_eng.paused, 0, 0)) {
            fill_silence(dst, avail_frames, g_eng.channels, g_eng.dev_bytes_per_sample, g_eng.is_dop, g_eng.dev_pack24_from_32);
            IAudioRenderClient_ReleaseBuffer(render, avail_frames, 0);
            continue;
        }

        size_t in_frame_sz = (size_t)g_eng.channels * (size_t)g_eng.in_bytes_per_sample;
        size_t need_bytes = (size_t)avail_frames * in_frame_sz;
        if (need_bytes > scratch_cap) {
            uint8_t *nb = (uint8_t *)realloc(scratch, need_bytes);
            if (!nb) {
                fill_silence(dst, avail_frames, g_eng.channels, g_eng.dev_bytes_per_sample, g_eng.is_dop, g_eng.dev_pack24_from_32);
                IAudioRenderClient_ReleaseBuffer(render, avail_frames, 0);
                break;
            }
            scratch = nb;
            scratch_cap = need_bytes;
        }

        size_t got = ring_pop(scratch, need_bytes);
        size_t got_frames = got / in_frame_sz;
        if (got_frames > 0) {
            render_convert_frames(scratch, dst, got_frames);
            InterlockedExchangeAdd64(&g_eng.frames_played, (LONGLONG)got_frames);
            if (g_eng.is_dop) {
                uint8_t last_m = scratch[(got_frames - 1) * in_frame_sz + 3];
                g_eng.dop_phase = (last_m == 0x05u) ? 1u : 0u;
            }
        }
        if (got_frames < avail_frames) {
            size_t rem = avail_frames - got_frames;
            uint8_t *tail = dst + got_frames * (size_t)g_eng.channels * (size_t)g_eng.dev_bytes_per_sample;
            fill_silence(tail, rem, g_eng.channels, g_eng.dev_bytes_per_sample, g_eng.is_dop, g_eng.dev_pack24_from_32);
            if (InterlockedCompareExchange(&g_eng.eof_reached, 0, 0) && ring_available() == 0) {
                IAudioRenderClient_ReleaseBuffer(render, avail_frames, 0);
                InterlockedExchange(&g_eng.finished, 1);
                if (g_eng.wasapi_stop_evt) {
                    WaitForSingleObject(g_eng.wasapi_stop_evt, 40);
                } else {
                    Sleep(40);
                }
                break;
            }
        }
        IAudioRenderClient_ReleaseBuffer(render, avail_frames, 0);
    }

    IAudioClient_Stop(client);
    IAudioClient_Reset(client);
    goto cleanup;

fail:
    g_eng.init_ok = 0;
    if (g_eng.init_done_evt) SetEvent(g_eng.init_done_evt);

cleanup:
    if (scratch) free(scratch);
    if (mmcss) AvRevertMmThreadCharacteristics(mmcss);
    if (audio_evt) CloseHandle(audio_evt);
    if (render) IAudioRenderClient_Release(render);
    if (client) IAudioClient_Release(client);
    if (device) IMMDevice_Release(device);
    if (enumerator) IMMDeviceEnumerator_Release(enumerator);
    CoUninitialize();
    return 0;
}

/* =========================================================================
 * ASIO Callback & STA Thread
 * ========================================================================= */
static void asio_write_channel_samples(long dbl_idx, size_t n_frames, const uint8_t *interleaved, size_t valid_frames) {
    int ch_cnt = g_eng.asio_use_channels;
    float vol = g_eng.is_dop ? 1.0f : g_eng.volume;
    uint32_t base_phase = g_eng.dop_phase;
    if (vol < 0.0f) vol = 0.0f;
    if (vol > 1.0f) vol = 1.0f;

    if (g_eng.is_dop && valid_frames > 0 && interleaved) {
        uint8_t last_m = interleaved[(valid_frames - 1) * (size_t)g_eng.channels * 4 + 3];
        base_phase = (last_m == 0x05u) ? 1u : 0u;
    }

    int c;
    for (c = 0; c < ch_cnt; ++c) {
        void *out_buf = g_eng.asio_bufs[c].buffers[dbl_idx];
        long stype = g_eng.asio_types[c];
        size_t i;

        if (!out_buf) continue;

        for (i = 0; i < n_frames; ++i) {
            uint8_t sbytes[4] = {0, 0, 0, 0};
            if (i < valid_frames) {
                const uint8_t *p = interleaved + (i * (size_t)g_eng.channels + (size_t)c) * 4;
                sbytes[0] = p[0];
                sbytes[1] = p[1];
                sbytes[2] = p[2];
                sbytes[3] = p[3];
            } else if (g_eng.is_dop) {
                uint32_t sil_idx = (uint32_t)(i - valid_frames);
                sbytes[0] = 0x00u;
                sbytes[1] = 0x69u;
                sbytes[2] = 0x69u;
                sbytes[3] = ((base_phase + sil_idx) & 1u) ? 0xFAu : 0x05u;
            }

            int32_t s32;
            memcpy(&s32, sbytes, 4);
            if (!g_eng.is_dop && vol < 0.999f && i < valid_frames) {
                s32 = (int32_t)((double)s32 * (double)vol);
                memcpy(sbytes, &s32, 4);
            }

            if (stype == ASIOSTInt32LSB) {
                ((int32_t *)out_buf)[i] = s32;
            } else if (stype == ASIOSTInt32LSB24) {
                /* 24-bit right-justified in low 3 bytes */
                uint8_t *dp = (uint8_t *)out_buf + i * 4;
                dp[0] = sbytes[1];
                dp[1] = sbytes[2];
                dp[2] = sbytes[3];
                dp[3] = (s32 < 0 && !g_eng.is_dop) ? 0xFFu : 0x00u;
            } else if (stype == ASIOSTInt24LSB) {
                uint8_t *dp = (uint8_t *)out_buf + i * 3;
                dp[0] = sbytes[1];
                dp[1] = sbytes[2];
                dp[2] = sbytes[3];
            } else if (stype == ASIOSTFloat32LSB) {
                ((float *)out_buf)[i] = (float)((double)s32 / 2147483648.0);
            } else if (stype == ASIOSTInt16LSB) {
                ((int16_t *)out_buf)[i] = (int16_t)(s32 >> 16);
            } else {
                ((int32_t *)out_buf)[i] = s32;
            }
        }
    }

    if (g_eng.is_dop) {
        size_t sil_frames = (n_frames > valid_frames) ? (n_frames - valid_frames) : 0;
        g_eng.dop_phase = (base_phase + (uint32_t)sil_frames) & 1u;
    }
}

static void asio_buffer_switch(long dbl_idx, ASIOBool direct_proc) {
    (void)direct_proc;
    size_t n_frames = (size_t)g_eng.asio_pref_size;
    size_t frame_bytes = (size_t)g_eng.channels * 4;
    size_t need = n_frames * frame_bytes;

    if (InterlockedCompareExchange(&g_eng.stop_req, 0, 0) || InterlockedCompareExchange(&g_eng.paused, 0, 0)) {
        asio_write_channel_samples(dbl_idx, n_frames, NULL, 0);
        if (g_eng.asio_drv && g_eng.asio_drv->lpVtbl->outputReady) {
            g_eng.asio_drv->lpVtbl->outputReady(g_eng.asio_drv);
        }
        return;
    }

    if (!g_eng.asio_scratch || need > g_eng.asio_scratch_cap) {
        n_frames = g_eng.asio_scratch ? (g_eng.asio_scratch_cap / frame_bytes) : 0;
        need = n_frames * frame_bytes;
    }

    size_t got = (need > 0 && g_eng.asio_scratch) ? ring_pop(g_eng.asio_scratch, need) : 0;
    size_t got_frames = got / frame_bytes;
    asio_write_channel_samples(dbl_idx, n_frames, g_eng.asio_scratch, got_frames);
    if (got_frames > 0) {
        InterlockedExchangeAdd64(&g_eng.frames_played, (LONGLONG)got_frames);
    }
    if (got_frames < n_frames && InterlockedCompareExchange(&g_eng.eof_reached, 0, 0) && ring_available() == 0) {
        InterlockedExchange(&g_eng.finished, 1);
    }
    if (g_eng.asio_drv && g_eng.asio_drv->lpVtbl->outputReady) {
        g_eng.asio_drv->lpVtbl->outputReady(g_eng.asio_drv);
    }
}

static ASIOTime *asio_buffer_switch_time_info(ASIOTime *params, long dbl_idx, ASIOBool direct_proc) {
    asio_buffer_switch(dbl_idx, direct_proc);
    return params;
}

static void asio_sample_rate_changed(ASIOSampleRate sr) { (void)sr; }

static long asio_message_cb(long selector, long value, void *msg, double *opt) {
    (void)msg;
    (void)opt;
    switch (selector) {
        case kAsioSelectorSupported:
            if (value == kAsioResetRequest || value == kAsioEngineVersion || value == kAsioResyncRequest)
                return 1;
            return 0;
        case kAsioEngineVersion:
            return 2;
        case kAsioResetRequest:
        case kAsioResyncRequest:
            return 1;
        case kAsioSupportsTimeInfo:
        case kAsioSupportsTimeCode:
            return 0;
        default:
            return 0;
    }
}

static int resolve_asio_clsid(const char *id_or_name, CLSID *out_clsid) {
    WCHAR wbuf[256];
    if (!id_or_name || !id_or_name[0]) return 0;

    if (id_or_name[0] == '{') {
        MultiByteToWideChar(CP_UTF8, 0, id_or_name, -1, wbuf, 256);
        return SUCCEEDED(CLSIDFromString(wbuf, out_clsid));
    }

    HKEY hAsio = NULL;
    if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, L"SOFTWARE\\ASIO", 0, KEY_READ | KEY_WOW64_64KEY, &hAsio) != ERROR_SUCCESS) {
        return 0;
    }
    MultiByteToWideChar(CP_UTF8, 0, id_or_name, -1, wbuf, 256);
    HKEY hSub = NULL;
    int ok = 0;
    if (RegOpenKeyExW(hAsio, wbuf, 0, KEY_READ | KEY_WOW64_64KEY, &hSub) == ERROR_SUCCESS) {
        WCHAR wclsid[128] = L"";
        DWORD sz = sizeof(wclsid), tp = 0;
        if (RegQueryValueExW(hSub, L"CLSID", NULL, &tp, (LPBYTE)wclsid, &sz) == ERROR_SUCCESS) {
            ok = SUCCEEDED(CLSIDFromString(wclsid, out_clsid));
        }
        RegCloseKey(hSub);
    }
    RegCloseKey(hAsio);
    return ok;
}

static DWORD WINAPI asio_thread_proc(LPVOID arg) {
    (void)arg;
    CLSID clsid;
    HRESULT hr;
    IASIO_Obj *drv = NULL;
    long in_ch = 0, out_ch = 0;
    long min_sz = 0, max_sz = 0, pref_sz = 0, gran = 0;
    int buffers_created = 0;
    int started = 0;

    CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);

    if (!g_eng.dev_id_utf8[0]) {
        /* Pick first ASIO driver from registry when System Default is selected */
        char list_buf[2048];
        if (audio_list_asio_drivers(list_buf, sizeof(list_buf)) <= 0) {
            set_err(g_eng.init_err, sizeof(g_eng.init_err), "No ASIO drivers found in Windows Registry.");
            goto fail;
        }
        const char *q = strstr(list_buf, "\"id\":\"");
        if (q) {
            q += 6;
            const char *qe = strchr(q, '"');
            if (qe && (size_t)(qe - q) < sizeof(g_eng.dev_id_utf8)) {
                memcpy(g_eng.dev_id_utf8, q, (size_t)(qe - q));
                g_eng.dev_id_utf8[qe - q] = '\0';
            }
        }
    }

    if (!resolve_asio_clsid(g_eng.dev_id_utf8, &clsid)) {
        set_err(g_eng.init_err, sizeof(g_eng.init_err), "Invalid ASIO driver CLSID or name.");
        goto fail;
    }

    /* IASIO drivers use IUnknown+ASIO methods; pass clsid as IID matching Steinberg COM convention */
    hr = CoCreateInstance(&clsid, NULL, CLSCTX_INPROC_SERVER, &clsid, (void **)&drv);
    if (FAILED(hr) || !drv) {
        snprintf(g_eng.init_err, sizeof(g_eng.init_err), "ASIO CoCreateInstance failed (0x%08lX).", (unsigned long)hr);
        goto fail;
    }
    g_eng.asio_drv = drv;

    if (!drv->lpVtbl->init(drv, NULL)) {
        char emsg[256] = "";
        drv->lpVtbl->getErrorMessage(drv, emsg);
        snprintf(g_eng.init_err, sizeof(g_eng.init_err), "ASIO init failed: %s", emsg[0] ? emsg : "Driver refused init");
        goto fail;
    }

    if (drv->lpVtbl->getChannels(drv, &in_ch, &out_ch) != ASE_OK || out_ch < g_eng.channels) {
        set_err(g_eng.init_err, sizeof(g_eng.init_err), "ASIO driver has insufficient output channels.");
        goto fail;
    }

    if (drv->lpVtbl->canSampleRate(drv, (double)g_eng.sample_rate) != ASE_OK) {
        snprintf(g_eng.init_err, sizeof(g_eng.init_err), "ASIO driver rejected %d Hz sample rate.", g_eng.sample_rate);
        goto fail;
    }
    if (drv->lpVtbl->setSampleRate(drv, (double)g_eng.sample_rate) != ASE_OK) {
        set_err(g_eng.init_err, sizeof(g_eng.init_err), "ASIO setSampleRate failed.");
        goto fail;
    }

    if (drv->lpVtbl->getBufferSize(drv, &min_sz, &max_sz, &pref_sz, &gran) != ASE_OK || pref_sz <= 0) {
        pref_sz = max_sz > 0 ? max_sz : 1024;
    }
    g_eng.asio_pref_size = pref_sz;
    g_eng.asio_use_channels = g_eng.channels;
    g_eng.asio_scratch_cap = (size_t)pref_sz * (size_t)g_eng.channels * 4;
    g_eng.asio_scratch = (uint8_t *)malloc(g_eng.asio_scratch_cap ? g_eng.asio_scratch_cap : 4096);
    if (!g_eng.asio_scratch) {
        set_err(g_eng.init_err, sizeof(g_eng.init_err), "ASIO scratch allocation failed.");
        goto fail;
    }

    memset(g_eng.asio_bufs, 0, sizeof(g_eng.asio_bufs));
    int c;
    for (c = 0; c < g_eng.asio_use_channels; ++c) {
        ASIOChannelInfo cinfo;
        memset(&cinfo, 0, sizeof(cinfo));
        cinfo.channel = c;
        cinfo.isInput = 0;
        if (drv->lpVtbl->getChannelInfo(drv, &cinfo) == ASE_OK) {
            g_eng.asio_types[c] = cinfo.type;
        } else {
            g_eng.asio_types[c] = ASIOSTInt32LSB;
        }
        if (g_eng.is_dop && (
                g_eng.asio_types[c] == ASIOSTInt16LSB ||
                g_eng.asio_types[c] == ASIOSTFloat32LSB ||
                g_eng.asio_types[c] == ASIOSTFloat64LSB)) {
            set_err(g_eng.init_err, sizeof(g_eng.init_err), "ASIO driver channel format does not support 24-bit DoP.");
            goto fail;
        }
        g_eng.asio_bufs[c].isInput = 0;
        g_eng.asio_bufs[c].channelNum = c;
    }

    memset(&g_eng.asio_cbs, 0, sizeof(g_eng.asio_cbs));
    g_eng.asio_cbs.bufferSwitch = asio_buffer_switch;
    g_eng.asio_cbs.sampleRateDidChange = asio_sample_rate_changed;
    g_eng.asio_cbs.asioMessage = asio_message_cb;
    g_eng.asio_cbs.bufferSwitchTimeInfo = asio_buffer_switch_time_info;

    if (drv->lpVtbl->createBuffers(drv, g_eng.asio_bufs, g_eng.asio_use_channels, pref_sz, &g_eng.asio_cbs) != ASE_OK) {
        set_err(g_eng.init_err, sizeof(g_eng.init_err), "ASIO createBuffers failed.");
        goto fail;
    }
    buffers_created = 1;

    if (drv->lpVtbl->start(drv) != ASE_OK) {
        set_err(g_eng.init_err, sizeof(g_eng.init_err), "ASIO start failed.");
        goto fail;
    }
    started = 1;

    g_eng.init_ok = 1;
    SetEvent(g_eng.init_done_evt);

    /* Pump STA COM messages cleanly until stop is signaled */
    while (!InterlockedCompareExchange(&g_eng.stop_req, 0, 0)) {
        MSG msg;
        while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        WaitForSingleObject(g_eng.asio_stop_evt, 30);
    }
    goto cleanup;

fail:
    g_eng.init_ok = 0;
    if (g_eng.init_done_evt) SetEvent(g_eng.init_done_evt);

cleanup:
    if (drv) {
        if (started) drv->lpVtbl->stop(drv);
        if (buffers_created) drv->lpVtbl->disposeBuffers(drv);
        drv->lpVtbl->Release(drv);
        g_eng.asio_drv = NULL;
    }
    if (g_eng.asio_scratch) {
        free(g_eng.asio_scratch);
        g_eng.asio_scratch = NULL;
        g_eng.asio_scratch_cap = 0;
    }
    CoUninitialize();
    return 0;
}

/* =========================================================================
 * Singleton Lifecycle API
 * ========================================================================= */
static void audio_close_locked(void) {
    InterlockedIncrement64(&g_eng.stream_gen);
    InterlockedExchange(&g_eng.stop_req, 1);
    if (g_eng.wasapi_stop_evt) {
        SetEvent(g_eng.wasapi_stop_evt);
    }
    if (g_eng.asio_stop_evt) {
        SetEvent(g_eng.asio_stop_evt);
    }
    if (g_eng.thread_handle) {
        WaitForSingleObject(g_eng.thread_handle, 4000);
        CloseHandle(g_eng.thread_handle);
        g_eng.thread_handle = NULL;
    }
    if (g_eng.init_done_evt) {
        CloseHandle(g_eng.init_done_evt);
        g_eng.init_done_evt = NULL;
    }
    if (g_eng.wasapi_stop_evt) {
        CloseHandle(g_eng.wasapi_stop_evt);
        g_eng.wasapi_stop_evt = NULL;
    }
    if (g_eng.asio_stop_evt) {
        CloseHandle(g_eng.asio_stop_evt);
        g_eng.asio_stop_evt = NULL;
    }
    InterlockedExchange(&g_eng.active, 0);
    g_eng.backend = BACKEND_NONE;
}

EXPORT void audio_close(void) {
    ensure_locks();
    EnterCriticalSection(&g_eng.api_lock);
    audio_close_locked();
    LeaveCriticalSection(&g_eng.api_lock);
}

EXPORT int audio_open_wasapi(
    const char *device_id_utf8,
    int exclusive,
    int sample_rate,
    int channels,
    int bits_per_sample,
    int valid_bits,
    int is_float,
    int is_dop,
    char *err_buf,
    int err_size
) {
    ensure_locks();
    EnterCriticalSection(&g_eng.api_lock);
    audio_close_locked();
    InterlockedIncrement64(&g_eng.stream_gen);

    ring_reset();
    InterlockedExchange(&g_eng.stop_req, 0);
    InterlockedExchange(&g_eng.paused, 0);
    InterlockedExchange(&g_eng.eof_reached, 0);
    InterlockedExchange(&g_eng.finished, 0);
    InterlockedExchange64(&g_eng.frames_played, 0);

    g_eng.backend = BACKEND_WASAPI;
    g_eng.req_exclusive = exclusive ? 1 : 0;
    g_eng.sample_rate = sample_rate > 0 ? sample_rate : 48000;
    g_eng.channels = (channels >= 1 && channels <= 8) ? channels : 2;
    g_eng.req_bits = bits_per_sample > 0 ? bits_per_sample : 32;
    g_eng.req_valid_bits = valid_bits > 0 ? valid_bits : g_eng.req_bits;
    g_eng.in_bytes_per_sample = g_eng.req_bits / 8;
    g_eng.in_is_float = is_float ? 1 : 0;
    g_eng.is_dop = is_dop ? 1 : 0;
    g_eng.dop_phase = 0;
    if (g_eng.is_dop) {
        g_eng.volume = 1.0f;
    }
    snprintf(g_eng.dev_id_utf8, sizeof(g_eng.dev_id_utf8), "%s", device_id_utf8 ? device_id_utf8 : "");
    g_eng.init_ok = 0;
    g_eng.init_err[0] = '\0';
    g_eng.init_done_evt = CreateEventW(NULL, TRUE, FALSE, NULL);
    g_eng.wasapi_stop_evt = CreateEventW(NULL, TRUE, FALSE, NULL);

    g_eng.thread_handle = CreateThread(NULL, 0, wasapi_thread_proc, NULL, 0, NULL);
    if (!g_eng.thread_handle) {
        set_err(err_buf, err_size, "Failed to spawn WASAPI render thread.");
        audio_close_locked();
        LeaveCriticalSection(&g_eng.api_lock);
        return -1;
    }

    WaitForSingleObject(g_eng.init_done_evt, 5000);
    if (!g_eng.init_ok) {
        set_err(err_buf, err_size, g_eng.init_err[0] ? g_eng.init_err : "WASAPI initialization timeout.");
        audio_close_locked();
        LeaveCriticalSection(&g_eng.api_lock);
        return -1;
    }

    InterlockedExchange(&g_eng.active, 1);
    LeaveCriticalSection(&g_eng.api_lock);
    return 0;
}

EXPORT int audio_open_asio(
    const char *clsid_or_name_utf8,
    int sample_rate,
    int channels,
    int is_dop,
    char *err_buf,
    int err_size
) {
    ensure_locks();
    EnterCriticalSection(&g_eng.api_lock);
    audio_close_locked();
    InterlockedIncrement64(&g_eng.stream_gen);

    ring_reset();
    InterlockedExchange(&g_eng.stop_req, 0);
    InterlockedExchange(&g_eng.paused, 0);
    InterlockedExchange(&g_eng.eof_reached, 0);
    InterlockedExchange(&g_eng.finished, 0);
    InterlockedExchange64(&g_eng.frames_played, 0);

    g_eng.backend = BACKEND_ASIO;
    g_eng.sample_rate = sample_rate > 0 ? sample_rate : 88200;
    g_eng.channels = (channels >= 1 && channels <= 8) ? channels : 2;
    g_eng.in_bytes_per_sample = 4; /* Caller feeds 32-bit PCM/24-in-32 or DoP int32 */
    g_eng.in_is_float = 0;
    g_eng.is_dop = is_dop ? 1 : 0;
    g_eng.dop_phase = 0;
    if (g_eng.is_dop) {
        g_eng.volume = 1.0f;
    }
    snprintf(g_eng.dev_id_utf8, sizeof(g_eng.dev_id_utf8), "%s", clsid_or_name_utf8 ? clsid_or_name_utf8 : "");
    g_eng.init_ok = 0;
    g_eng.init_err[0] = '\0';
    g_eng.init_done_evt = CreateEventW(NULL, TRUE, FALSE, NULL);
    g_eng.asio_stop_evt = CreateEventW(NULL, TRUE, FALSE, NULL);

    g_eng.thread_handle = CreateThread(NULL, 0, asio_thread_proc, NULL, 0, NULL);
    if (!g_eng.thread_handle) {
        set_err(err_buf, err_size, "Failed to spawn ASIO thread.");
        audio_close_locked();
        LeaveCriticalSection(&g_eng.api_lock);
        return -1;
    }

    WaitForSingleObject(g_eng.init_done_evt, 6000);
    if (!g_eng.init_ok) {
        set_err(err_buf, err_size, g_eng.init_err[0] ? g_eng.init_err : "ASIO initialization timeout.");
        audio_close_locked();
        LeaveCriticalSection(&g_eng.api_lock);
        return -1;
    }

    InterlockedExchange(&g_eng.active, 1);
    LeaveCriticalSection(&g_eng.api_lock);
    return 0;
}

EXPORT uint64_t audio_get_stream_id(void) {
    LONGLONG g = InterlockedCompareExchange64(&g_eng.stream_gen, 0, 0);
    return g > 0 ? (uint64_t)g : 0ULL;
}

EXPORT int audio_write_stream(uint64_t stream_id, const uint8_t *data, int n_bytes) {
    if (!data || n_bytes <= 0) return 0;
    if ((uint64_t)InterlockedCompareExchange64(&g_eng.stream_gen, 0, 0) != stream_id) {
        return -1;
    }
    if (!InterlockedCompareExchange(&g_eng.active, 0, 0) || InterlockedCompareExchange(&g_eng.stop_req, 0, 0)) {
        return -1;
    }
    size_t pushed = ring_push(data, (size_t)n_bytes);
    if (pushed == 0) {
        Sleep(4);
        if ((uint64_t)InterlockedCompareExchange64(&g_eng.stream_gen, 0, 0) != stream_id) {
            return -1;
        }
        if (!InterlockedCompareExchange(&g_eng.active, 0, 0) || InterlockedCompareExchange(&g_eng.stop_req, 0, 0)) {
            return -1;
        }
        pushed = ring_push(data, (size_t)n_bytes);
    }
    return (int)pushed;
}

EXPORT int audio_write(const uint8_t *data, int n_bytes) {
    if (!data || n_bytes <= 0) return 0;
    if (!InterlockedCompareExchange(&g_eng.active, 0, 0) || InterlockedCompareExchange(&g_eng.stop_req, 0, 0)) {
        return -1;
    }
    size_t pushed = ring_push(data, (size_t)n_bytes);
    if (pushed == 0) {
        Sleep(4);
        if (InterlockedCompareExchange(&g_eng.stop_req, 0, 0)) return -1;
        pushed = ring_push(data, (size_t)n_bytes);
    }
    return (int)pushed;
}

EXPORT void audio_set_eof(void) {
    InterlockedExchange(&g_eng.eof_reached, 1);
}

EXPORT void audio_set_paused(int paused) {
    InterlockedExchange(&g_eng.paused, paused ? 1 : 0);
}

EXPORT void audio_set_volume(float vol_0_to_1) {
    if (g_eng.is_dop) {
        g_eng.volume = 1.0f;
        return;
    }
    if (vol_0_to_1 < 0.0f) vol_0_to_1 = 0.0f;
    if (vol_0_to_1 > 1.0f) vol_0_to_1 = 1.0f;
    g_eng.volume = vol_0_to_1;
}

EXPORT uint64_t audio_get_position_frames(void) {
    LONGLONG p = InterlockedCompareExchange64(&g_eng.frames_played, 0, 0);
    return p > 0 ? (uint64_t)p : 0ULL;
}

EXPORT int audio_is_finished(void) {
    return InterlockedCompareExchange(&g_eng.finished, 0, 0) ? 1 : 0;
}
