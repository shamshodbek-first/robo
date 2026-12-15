#pragma once

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void navox_free_buf(void *ptr);
void navox_shutdown_native(void);

/* -------- Wayland LayerShellQt Overlays -------- */
int navox_ls_configure(
    void *qwindow_ptr,
    int layer,
    int anchors,
    int left_margin,
    int top_margin,
    int right_margin,
    int bottom_margin,
    int kb_interactivity,
    int exclusive_zone,
    const char *scope
);
int navox_ls_set_margins(void *qwindow_ptr, int left, int top, int right, int bottom);
int navox_ls_set_keyboard(void *qwindow_ptr, int kb_interactivity);
int navox_ls_set_layer(void *qwindow_ptr, int layer);
int navox_ls_set_mask_frame(void *qwindow_ptr, int width, int height, int thickness);
int navox_ls_set_blur(void *qwindow_ptr, int enable);
int navox_ls_set_rounded_blur(void *qwindow_ptr, int enable, int x, int y, int width, int height, int radius);

/* -------- KWin ScreenShot2 + C++ LibTesseract OCR -------- */
int navox_capture_jpeg(
    int max_width,
    int show_grid,
    const int *region4,
    const int *last_click2,
    uint8_t **out_buf,
    int *out_len,
    int *out_native_w,
    int *out_native_h
);
int navox_capture_luma_thumb(int thumb_w, int thumb_h, uint8_t *out_bytes);
int navox_find_text_ocr_json(
    const char *query,
    const int *region4,
    char **out_json
);

/* -------- Native Audio I/O (PipeWire/Pulse) + WebRTC + 24-Band FFT -------- */
typedef struct NavoxDspHandle NavoxDspHandle;
NavoxDspHandle *navox_dsp_create(int sample_rate);
void navox_dsp_destroy(NavoxDspHandle *h);
void navox_dsp_set_enabled(NavoxDspHandle *h, int enabled, int aec_enabled, int rnnoise_enabled);
void navox_dsp_feed_far_pcm24k(NavoxDspHandle *h, const int16_t *pcm24k, int num_samples);
void navox_dsp_clear_far(NavoxDspHandle *h);
int navox_dsp_process_near_pcm16k(
    NavoxDspHandle *h,
    const int16_t *in_pcm16k,
    int num_samples,
    int16_t *out_pcm16k,
    float *out_rms,
    float *out_spectrum24,
    int *out_speech_detected
);
void navox_compute_spectrum24(const int16_t *pcm, int num_samples, float *out_spectrum24, float *out_rms);

typedef struct NavoxAudioStream NavoxAudioStream;
NavoxAudioStream *navox_audio_open_capture(const char *device, int sample_rate, int channels, int latency_msec);
int navox_audio_read(NavoxAudioStream *st, void *buf, int bytes);
NavoxAudioStream *navox_audio_open_playback(const char *device, int sample_rate, int channels, int latency_msec);
int navox_audio_write(NavoxAudioStream *st, const void *buf, int bytes);
int navox_audio_drain(NavoxAudioStream *st);
void navox_audio_close(NavoxAudioStream *st);

/* -------- Native C++ /dev/uinput Pointer & Keyboard -------- */
typedef struct NavoxInputHandle NavoxInputHandle;
NavoxInputHandle *navox_input_create(int screen_w, int screen_h);
void navox_input_destroy(NavoxInputHandle *h);
void navox_input_set_screen_size(NavoxInputHandle *h, int screen_w, int screen_h);
int navox_input_move(NavoxInputHandle *h, int x, int y, int human_like);
int navox_input_click(NavoxInputHandle *h, int btn_code, int x, int y, int double_click, int move_first);
int navox_input_drag(NavoxInputHandle *h, int sx, int sy, int ex, int ey);
int navox_input_scroll(NavoxInputHandle *h, int delta, int steps);
int navox_input_key_combo(NavoxInputHandle *h, const int *codes, int count);
int navox_input_type_ascii(NavoxInputHandle *h, const char *text, int press_enter);
void navox_input_get_pos(NavoxInputHandle *h, int *out_x, int *out_y);

/* -------- Stage 1: Native C++ libevdev Watcher, AT-SPI Caret & Wayland Clipboard -------- */
enum NavoxEvdevEventKind {
    NAVOX_EV_TRIGGER = 1,
    NAVOX_EV_ESCAPE = 2,
    NAVOX_EV_MOUSE_PRESS = 3,
    NAVOX_EV_MOUSE_RELEASE = 4,
    NAVOX_EV_ANY_KEY = 5,
    NAVOX_EV_TYPE_TO_SIRI = 6,
    NAVOX_EV_SELECTION_KEY = 7,
    NAVOX_EV_TYPING_KEY = 8,
    NAVOX_EV_COMPOSE_HOTKEY = 9
};
typedef void (*NavoxEvdevCallback)(int event_kind, int key_code, void *user_data);
typedef struct NavoxEvdevHandle NavoxEvdevHandle;
NavoxEvdevHandle *navox_evdev_create(NavoxEvdevCallback cb, void *user_data, float debounce_sec);
void navox_evdev_destroy(NavoxEvdevHandle *h);

int navox_atspi_find_caret(const char *active_win_cls, int *out_x, int *out_y);
int navox_clipboard_set(const char *text);
int navox_clipboard_get(int primary_mode, char **out_text);

/* -------- Stage 2: Native C++ Silero VAD + Sherpa-ONNX Wake Engine -------- */
typedef struct NavoxWakeHandle NavoxWakeHandle;
NavoxWakeHandle *navox_wake_create(
    const char *sherpa_capi_so,
    const char *silero_vad_onnx,
    const char *kws_dir,
    const char *keywords_file,
    int sample_rate
);
void navox_wake_destroy(NavoxWakeHandle *h);
void navox_wake_reset(NavoxWakeHandle *h);
int navox_wake_process_pcm16(
    NavoxWakeHandle *h,
    const int16_t *pcm16,
    int num_samples,
    int *out_speech_ended,
    int16_t **out_segment_pcm16,
    int *out_segment_samples,
    char **out_keyword,
    char **out_asr_text
);

/* -------- Stage 3: Native C++ QPainter ARGB32 Aura & Siri Orb Renderer -------- */
int navox_render_aura_argb32(
    int width,
    int height,
    int thickness,
    float phase,
    float amp,
    float vis,
    int state_code,
    uint32_t c1_rgb,
    uint32_t c2_rgb,
    uint32_t c3_rgb,
    uint8_t *out_argb32,
    int out_stride
);
int navox_render_orb_argb32(
    int width,
    int height,
    float phase,
    float amp,
    int thinking,
    uint32_t c1_rgb,
    uint32_t c2_rgb,
    uint32_t c3_rgb,
    uint8_t *out_argb32,
    int out_stride
);
int navox_render_gate_card_argb32(
    int width,
    int height,
    float phase,
    uint32_t flash_rgb,
    float flash_alpha,
    uint8_t *out_argb32,
    int out_stride
);

/* -------- Stage 4: Native C++ Desktop App Scanner & SQLite Document Search -------- */
int navox_scan_desktop_apps_json(char **out_json);
int navox_search_docs_sqlite_json(const char *db_path, const char *query, int limit, char **out_json);

/* -------- Stage 5: Native C++ Telemetry, Process List & Pruned File Finder -------- */
int navox_get_telemetry_json(char **out_json);
int navox_list_processes_json(int limit, char **out_json);
int navox_find_files_json(const char *root_dir, const char *query, int max_results, int max_depth, char **out_json);

#ifdef __cplusplus
}
#endif
