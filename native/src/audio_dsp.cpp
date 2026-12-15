#include "navox_native.h"

#include <modules/audio_processing/include/audio_processing.h>
#include <pulse/error.h>
#include <pulse/simple.h>
#include <rnnoise.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <mutex>
#include <vector>

namespace {

constexpr double kPi = 3.14159265358979323846;

void compute_rms_and_fft24(const int16_t *pcm, int num_samples, float *out_spec24, float *out_rms) {
    if (!pcm || num_samples <= 0) {
        if (out_rms) *out_rms = 0.0f;
        if (out_spec24) std::fill(out_spec24, out_spec24 + 24, 0.0f);
        return;
    }

    double sum_sq = 0.0;
    for (int i = 0; i < num_samples; ++i) {
        const double v = double(pcm[i]) / 32768.0;
        sum_sq += v * v;
    }
    const float rms = float(std::min(1.0, std::sqrt(sum_sq / double(num_samples))));
    if (out_rms) *out_rms = rms;
    if (!out_spec24) return;

    if (num_samples < 32) {
        std::fill(out_spec24, out_spec24 + 24, 0.0f);
        return;
    }

    // 24 log-spaced Goertzel energy bands calibrated for lively 100 Hz .. 4800 Hz speech motion
    const int bins = 24;
    const double sr_approx = (num_samples >= 800) ? 24000.0 : 16000.0;
    const double f_min = 100.0;
    const double f_max = 4800.0;

    std::vector<double> win(static_cast<size_t>(num_samples), 0.0);
    for (int i = 0; i < num_samples; ++i) {
        const double h = 0.5 * (1.0 - std::cos((2.0 * kPi * double(i)) / double(num_samples - 1)));
        win[size_t(i)] = (double(pcm[i]) / 32768.0) * h;
    }

    double raw_bands[24]{};
    const double norm_div = std::max(1.0, double(num_samples) * 0.042);
    for (int b = 0; b < bins; ++b) {
        const double t = double(b) / double(bins - 1);
        const double freq = f_min * std::pow(f_max / f_min, t);
        const double w = (2.0 * kPi * freq) / sr_approx;
        const double coeff = 2.0 * std::cos(w);
        double q1 = 0.0, q2 = 0.0;
        for (int i = 0; i < num_samples; ++i) {
            const double q0 = coeff * q1 - q2 + win[size_t(i)];
            q2 = q1;
            q1 = q0;
        }
        const double power = std::max(0.0, q1 * q1 + q2 * q2 - q1 * q2 * coeff);
        const double mag = std::max(0.0, (std::sqrt(power) / norm_div) - 0.012);
        raw_bands[b] = std::min(1.0, std::pow(mag, 0.52) * 1.15);
    }

    for (int b = 0; b < bins; ++b) {
        const double prev = raw_bands[std::max(0, b - 1)];
        const double cur = raw_bands[b];
        const double next = raw_bands[std::min(bins - 1, b + 1)];
        out_spec24[b] = float(std::min(1.0, prev * 0.22 + cur * 0.56 + next * 0.22));
    }
}

}  // namespace

struct NavoxDspHandle {
    int sample_rate = 16000;
    bool enabled = true;
    bool aec_enabled = true;
    bool rnnoise_enabled = false;
    rtc::scoped_refptr<webrtc::AudioProcessing> apm;
    DenoiseState *rn = nullptr;
    std::mutex mu;
    std::deque<int16_t> far_q16k;
    int speech_hang = 0;
};

struct NavoxAudioStream {
    pa_simple *pa = nullptr;
    bool is_capture = false;
};

extern "C" {

NavoxDspHandle *navox_dsp_create(int sample_rate) {
    auto *h = new NavoxDspHandle();
    h->sample_rate = (sample_rate == 8000 || sample_rate == 16000 || sample_rate == 32000 || sample_rate == 48000)
        ? sample_rate
        : 16000;

    webrtc::AudioProcessingBuilder builder;
    h->apm = builder.Create();
    if (h->apm) {
        webrtc::AudioProcessing::Config cfg;
        cfg.high_pass_filter.enabled = true;
        cfg.high_pass_filter.apply_in_full_band = true;

        cfg.echo_canceller.enabled = false;
        cfg.echo_canceller.mobile_mode = false;
        cfg.echo_canceller.enforce_high_pass_filtering = true;

        cfg.noise_suppression.enabled = true;
        cfg.noise_suppression.level = webrtc::AudioProcessing::Config::NoiseSuppression::kLow;
        cfg.noise_suppression.analyze_linear_aec_output_when_available = false;

        cfg.gain_controller2.enabled = false;

        cfg.voice_detection.enabled = true;
        h->apm->ApplyConfig(cfg);
    }
    h->rn = rnnoise_create(nullptr);
    return h;
}

void navox_dsp_destroy(NavoxDspHandle *h) {
    if (!h) return;
    if (h->rn) {
        rnnoise_destroy(h->rn);
        h->rn = nullptr;
    }
    h->apm = nullptr;
    delete h;
}

void navox_dsp_set_enabled(NavoxDspHandle *h, int enabled, int aec_enabled, int rnnoise_enabled) {
    if (!h) return;
    std::lock_guard<std::mutex> lock(h->mu);
    h->enabled = (enabled != 0);
    h->aec_enabled = (aec_enabled != 0);
    h->rnnoise_enabled = (rnnoise_enabled != 0);
    if (h->apm) {
        webrtc::AudioProcessing::Config cfg;
        cfg.high_pass_filter.enabled = true;
        cfg.echo_canceller.enabled = h->aec_enabled;
        cfg.echo_canceller.mobile_mode = false;
        cfg.noise_suppression.enabled = h->enabled;
        cfg.noise_suppression.level = webrtc::AudioProcessing::Config::NoiseSuppression::kLow;
        cfg.gain_controller2.enabled = false;
        cfg.voice_detection.enabled = true;
        h->apm->ApplyConfig(cfg);
    }
}

void navox_dsp_feed_far_pcm24k(NavoxDspHandle *h, const int16_t *pcm24k, int num_samples) {
    if (!h || !pcm24k || num_samples <= 0) return;
    // Linear 3:2 resample 24kHz -> 16kHz for WebRTC AEC3 render reference
    std::lock_guard<std::mutex> lock(h->mu);
    const double step = 24000.0 / double(h->sample_rate);
    const int out_n = int(double(num_samples) / step);
    for (int i = 0; i < out_n; ++i) {
        const double pos = double(i) * step;
        const int idx = std::min(num_samples - 1, int(pos));
        const int next_idx = std::min(num_samples - 1, idx + 1);
        const double frac = pos - double(idx);
        const double s = double(pcm24k[idx]) * (1.0 - frac) + double(pcm24k[next_idx]) * frac;
        h->far_q16k.push_back(int16_t(std::clamp(int(std::lrint(s)), -32768, 32767)));
    }
    // Cap buffered far-end history (~1.5s)
    const size_t max_q = size_t(h->sample_rate * 3 / 2);
    while (h->far_q16k.size() > max_q) {
        h->far_q16k.pop_front();
    }
}

void navox_dsp_clear_far(NavoxDspHandle *h) {
    if (!h) return;
    std::lock_guard<std::mutex> lock(h->mu);
    h->far_q16k.clear();
}

int navox_dsp_process_near_pcm16k(
    NavoxDspHandle *h,
    const int16_t *in_pcm16k,
    int num_samples,
    int16_t *out_pcm16k,
    float *out_rms,
    float *out_spectrum24,
    int *out_speech_detected
) {
    if (!h || !in_pcm16k || !out_pcm16k || num_samples <= 0) return -1;

    std::lock_guard<std::mutex> lock(h->mu);
    if (!h->enabled || !h->apm) {
        std::memcpy(out_pcm16k, in_pcm16k, size_t(num_samples) * sizeof(int16_t));
        compute_rms_and_fft24(out_pcm16k, num_samples, out_spectrum24, out_rms);
        if (out_speech_detected) *out_speech_detected = 0;
        return 0;
    }

    const int frame10 = h->sample_rate / 100;  // 160 @ 16kHz
    const webrtc::StreamConfig sc(h->sample_rate, 1);
    const bool has_far = h->aec_enabled && (int(h->far_q16k.size()) >= frame10);
    if (h->apm) {
        const auto cur_cfg = h->apm->GetConfig();
        if (cur_cfg.echo_canceller.enabled != has_far) {
            auto next_cfg = cur_cfg;
            next_cfg.echo_canceller.enabled = has_far;
            h->apm->ApplyConfig(next_cfg);
        }
    }

    std::memcpy(out_pcm16k, in_pcm16k, size_t(num_samples) * sizeof(int16_t));
    int16_t far_buf[480];
    int16_t far_dummy[480];

    for (int offset = 0; offset + frame10 <= num_samples; offset += frame10) {
        if (has_far && int(h->far_q16k.size()) >= frame10) {
            for (int k = 0; k < frame10; ++k) {
                far_buf[k] = h->far_q16k.front();
                h->far_q16k.pop_front();
            }
            h->apm->ProcessReverseStream(far_buf, sc, sc, far_dummy);
        }
        h->apm->ProcessStream(out_pcm16k + offset, sc, sc, out_pcm16k + offset);
    }

    // Soft transparent peak guard
    for (int i = 0; i < num_samples; ++i) {
        const float s = float(out_pcm16k[i]) / 32768.0f;
        const float abs_s = std::fabs(s);
        if (abs_s > 0.88f) {
            const float sign = (s >= 0.0f) ? 1.0f : -1.0f;
            const float limited = sign * (0.88f + 0.10f * std::tanh((abs_s - 0.88f) * 4.0f));
            out_pcm16k[i] = int16_t(std::clamp(int(std::lrint(limited * 32767.0f)), -32768, 32767));
        }
    }

    compute_rms_and_fft24(out_pcm16k, num_samples, out_spectrum24, out_rms);
    if (out_speech_detected) {
        const auto stats = h->apm->GetStatistics();
        bool vd = stats.voice_detected.value_or(false);
        if (vd) {
            h->speech_hang = 7;
        } else if (h->speech_hang > 0) {
            --h->speech_hang;
            vd = true;
        }
        *out_speech_detected = vd ? 1 : 0;
    }
    return 0;
}

void navox_compute_spectrum24(const int16_t *pcm, int num_samples, float *out_spectrum24, float *out_rms) {
    compute_rms_and_fft24(pcm, num_samples, out_spectrum24, out_rms);
}

NavoxAudioStream *navox_audio_open_capture(const char *device, int sample_rate, int channels, int latency_msec) {
    pa_sample_spec ss{};
    ss.format = PA_SAMPLE_S16LE;
    ss.rate = uint32_t(sample_rate > 0 ? sample_rate : 16000);
    ss.channels = uint8_t(channels > 0 ? channels : 1);

    pa_buffer_attr ba{};
    const uint32_t bytes_per_sec = ss.rate * ss.channels * 2U;
    const uint32_t frag = std::max<uint32_t>(320, (bytes_per_sec * uint32_t(std::max(10, latency_msec))) / 1000U);
    ba.maxlength = uint32_t(-1);
    ba.tlength = uint32_t(-1);
    ba.prebuf = uint32_t(-1);
    ba.minreq = uint32_t(-1);
    ba.fragsize = frag;

    int err = 0;
    const char *dev = (device && device[0] != '\0') ? device : nullptr;
    pa_simple *pa = pa_simple_new(
        nullptr,
        "Navox AI Pro",
        PA_STREAM_RECORD,
        dev,
        "Voice Input",
        &ss,
        nullptr,
        &ba,
        &err
    );
    if (!pa) return nullptr;
    auto *st = new NavoxAudioStream();
    st->pa = pa;
    st->is_capture = true;
    return st;
}

int navox_audio_read(NavoxAudioStream *st, void *buf, int bytes) {
    if (!st || !st->pa || !buf || bytes <= 0) return -1;
    int err = 0;
    if (pa_simple_read(st->pa, buf, size_t(bytes), &err) < 0) {
        return -1;
    }
    return bytes;
}

NavoxAudioStream *navox_audio_open_playback(const char *device, int sample_rate, int channels, int latency_msec) {
    pa_sample_spec ss{};
    ss.format = PA_SAMPLE_S16LE;
    ss.rate = uint32_t(sample_rate > 0 ? sample_rate : 24000);
    ss.channels = uint8_t(channels > 0 ? channels : 1);

    pa_buffer_attr ba{};
    const uint32_t bytes_per_sec = ss.rate * ss.channels * 2U;
    const uint32_t tlen = std::max<uint32_t>(480, (bytes_per_sec * uint32_t(std::max(15, latency_msec))) / 1000U);
    ba.maxlength = uint32_t(-1);
    ba.tlength = tlen;
    ba.prebuf = tlen / 2;
    ba.minreq = uint32_t(-1);
    ba.fragsize = uint32_t(-1);

    int err = 0;
    const char *dev = (device && device[0] != '\0') ? device : nullptr;
    pa_simple *pa = pa_simple_new(
        nullptr,
        "Navox AI Pro",
        PA_STREAM_PLAYBACK,
        dev,
        "Assistant Speech",
        &ss,
        nullptr,
        &ba,
        &err
    );
    if (!pa) return nullptr;
    auto *st = new NavoxAudioStream();
    st->pa = pa;
    st->is_capture = false;
    return st;
}

int navox_audio_write(NavoxAudioStream *st, const void *buf, int bytes) {
    if (!st || !st->pa || !buf || bytes <= 0) return -1;
    int err = 0;
    if (pa_simple_write(st->pa, buf, size_t(bytes), &err) < 0) {
        return -1;
    }
    return bytes;
}

int navox_audio_drain(NavoxAudioStream *st) {
    if (!st || !st->pa) return -1;
    int err = 0;
    return pa_simple_drain(st->pa, &err) < 0 ? -1 : 0;
}

void navox_audio_close(NavoxAudioStream *st) {
    if (!st) return;
    if (st->pa) {
        pa_simple_free(st->pa);
        st->pa = nullptr;
    }
    delete st;
}

}  // extern "C"
