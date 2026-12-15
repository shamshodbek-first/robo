#include "navox_native.h"

#include <sherpa-onnx/c-api/c-api.h>
#include <dlfcn.h>

#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <filesystem>
#include <mutex>
#include <string>
#include <vector>

namespace fs = std::filesystem;

namespace {

double now_sec() {
    using namespace std::chrono;
    return duration<double>(steady_clock::now().time_since_epoch()).count();
}

char *dup_cstr(const std::string &s) {
    char *p = static_cast<char *>(std::malloc(s.size() + 1));
    if (!p) return nullptr;
    if (!s.empty()) std::memcpy(p, s.data(), s.size());
    p[s.size()] = '\0';
    return p;
}

std::string pick_onnx_file(const fs::path &dir, const std::string &stem, bool prefer_int8) {
    fs::path p1 = dir / (stem + (prefer_int8 ? ".int8.onnx" : ".onnx"));
    if (fs::is_regular_file(p1)) return p1.string();
    fs::path p2 = dir / (stem + (prefer_int8 ? ".onnx" : ".int8.onnx"));
    if (fs::is_regular_file(p2)) return p2.string();
    return "";
}

struct SherpaSymTable {
    void *so = nullptr;
    decltype(&SherpaOnnxCreateKeywordSpotter) create_kws = nullptr;
    decltype(&SherpaOnnxDestroyKeywordSpotter) destroy_kws = nullptr;
    decltype(&SherpaOnnxCreateKeywordStream) create_kws_stream = nullptr;
    decltype(&SherpaOnnxIsKeywordStreamReady) is_kws_ready = nullptr;
    decltype(&SherpaOnnxDecodeKeywordStream) decode_kws = nullptr;
    decltype(&SherpaOnnxResetKeywordStream) reset_kws = nullptr;
    decltype(&SherpaOnnxGetKeywordResult) get_kws_result = nullptr;
    decltype(&SherpaOnnxDestroyKeywordResult) destroy_kws_result = nullptr;

    decltype(&SherpaOnnxCreateVoiceActivityDetector) create_vad = nullptr;
    decltype(&SherpaOnnxDestroyVoiceActivityDetector) destroy_vad = nullptr;
    decltype(&SherpaOnnxVoiceActivityDetectorAcceptWaveform) vad_accept = nullptr;
    decltype(&SherpaOnnxVoiceActivityDetectorEmpty) vad_empty = nullptr;
    decltype(&SherpaOnnxVoiceActivityDetectorPop) vad_pop = nullptr;
    decltype(&SherpaOnnxVoiceActivityDetectorDetected) vad_detected = nullptr;
    decltype(&SherpaOnnxVoiceActivityDetectorReset) vad_reset = nullptr;

    decltype(&SherpaOnnxCreateOnlineRecognizer) create_asr = nullptr;
    decltype(&SherpaOnnxDestroyOnlineRecognizer) destroy_asr = nullptr;
    decltype(&SherpaOnnxCreateOnlineStream) create_asr_stream = nullptr;
    decltype(&SherpaOnnxDestroyOnlineStream) destroy_asr_stream = nullptr;
    decltype(&SherpaOnnxOnlineStreamAcceptWaveform) asr_accept = nullptr;
    decltype(&SherpaOnnxIsOnlineStreamReady) asr_ready = nullptr;
    decltype(&SherpaOnnxDecodeOnlineStream) asr_decode = nullptr;
    decltype(&SherpaOnnxGetOnlineStreamResult) asr_result = nullptr;
    decltype(&SherpaOnnxDestroyOnlineRecognizerResult) destroy_asr_result = nullptr;
    decltype(&SherpaOnnxOnlineStreamInputFinished) asr_finished = nullptr;

    bool load(const char *so_path) {
        if (!so_path || !*so_path) return false;
        so = dlopen(so_path, RTLD_LAZY | RTLD_LOCAL);
        if (!so) return false;
        auto sym = [&](auto &fn, const char *name) -> bool {
            fn = reinterpret_cast<std::decay_t<decltype(fn)>>(dlsym(so, name));
            return fn != nullptr;
        };
        bool ok = true;
        ok &= sym(create_kws, "SherpaOnnxCreateKeywordSpotter");
        ok &= sym(destroy_kws, "SherpaOnnxDestroyKeywordSpotter");
        ok &= sym(create_kws_stream, "SherpaOnnxCreateKeywordStream");
        ok &= sym(is_kws_ready, "SherpaOnnxIsKeywordStreamReady");
        ok &= sym(decode_kws, "SherpaOnnxDecodeKeywordStream");
        ok &= sym(reset_kws, "SherpaOnnxResetKeywordStream");
        ok &= sym(get_kws_result, "SherpaOnnxGetKeywordResult");
        ok &= sym(destroy_kws_result, "SherpaOnnxDestroyKeywordResult");

        sym(create_vad, "SherpaOnnxCreateVoiceActivityDetector");
        sym(destroy_vad, "SherpaOnnxDestroyVoiceActivityDetector");
        sym(vad_accept, "SherpaOnnxVoiceActivityDetectorAcceptWaveform");
        sym(vad_empty, "SherpaOnnxVoiceActivityDetectorEmpty");
        sym(vad_pop, "SherpaOnnxVoiceActivityDetectorPop");
        sym(vad_detected, "SherpaOnnxVoiceActivityDetectorDetected");
        sym(vad_reset, "SherpaOnnxVoiceActivityDetectorReset");

        sym(create_asr, "SherpaOnnxCreateOnlineRecognizer");
        sym(destroy_asr, "SherpaOnnxDestroyOnlineRecognizer");
        sym(create_asr_stream, "SherpaOnnxCreateOnlineStream");
        sym(destroy_asr_stream, "SherpaOnnxDestroyOnlineStream");
        sym(asr_accept, "SherpaOnnxOnlineStreamAcceptWaveform");
        sym(asr_ready, "SherpaOnnxIsOnlineStreamReady");
        sym(asr_decode, "SherpaOnnxDecodeOnlineStream");
        sym(asr_result, "SherpaOnnxGetOnlineStreamResult");
        sym(destroy_asr_result, "SherpaOnnxDestroyOnlineRecognizerResult");
        sym(asr_finished, "SherpaOnnxOnlineStreamInputFinished");
        if (!ok) {
            dlclose(so);
            so = nullptr;
        }
        return ok;
    }

    void unload() {
        if (so) {
            dlclose(so);
            so = nullptr;
        }
    }
};

}  // namespace

struct NavoxWakeHandle {
    SherpaSymTable sym;
    int sample_rate = 16000;
    const SherpaOnnxKeywordSpotter *kws = nullptr;
    const SherpaOnnxOnlineStream *kws_stream = nullptr;
    const SherpaOnnxVoiceActivityDetector *vad = nullptr;
    const SherpaOnnxOnlineRecognizer *asr = nullptr;

    std::mutex mu;
    std::vector<float> vad_buf;
    std::deque<std::vector<float>> pre_roll;
    std::vector<float> speech_f32;
    std::vector<int16_t> speech_i16;
    bool speech_open = false;
    double vad_hangover_until = 0.0;
};

namespace {

std::string decode_kws_ready_locked(NavoxWakeHandle *h) {
    if (!h->kws || !h->kws_stream) return "";
    while (h->sym.is_kws_ready(h->kws, h->kws_stream)) {
        h->sym.decode_kws(h->kws, h->kws_stream);
        const SherpaOnnxKeywordResult *r = h->sym.get_kws_result(h->kws, h->kws_stream);
        if (r) {
            std::string kw = (r->keyword && *r->keyword) ? std::string(r->keyword) : "";
            h->sym.destroy_kws_result(r);
            if (!kw.empty()) {
                h->sym.reset_kws(h->kws, h->kws_stream);
                return kw;
            }
        }
    }
    return "";
}

std::string decode_asr_segment_locked(NavoxWakeHandle *h, const std::vector<float> &samples) {
    if (!h->asr || !h->sym.create_asr_stream || samples.empty()) return "";
    const SherpaOnnxOnlineStream *st = h->sym.create_asr_stream(h->asr);
    if (!st) return "";
    h->sym.asr_accept(st, h->sample_rate, samples.data(), int32_t(samples.size()));
    std::vector<float> tail(size_t(h->sample_rate * 4 / 5), 0.0f);
    h->sym.asr_accept(st, h->sample_rate, tail.data(), int32_t(tail.size()));
    h->sym.asr_finished(st);
    while (h->sym.asr_ready(h->asr, st)) {
        h->sym.asr_decode(h->asr, st);
    }
    std::string txt;
    const SherpaOnnxOnlineRecognizerResult *res = h->sym.asr_result(h->asr, st);
    if (res) {
        if (res->text) txt = res->text;
        h->sym.destroy_asr_result(res);
    }
    h->sym.destroy_asr_stream(st);
    return txt;
}

}  // namespace

extern "C" {

NavoxWakeHandle *navox_wake_create(
    const char *sherpa_capi_so,
    const char *silero_vad_onnx,
    const char *kws_dir,
    const char *keywords_file,
    int sample_rate
) {
    if (!sherpa_capi_so || !kws_dir || !keywords_file) return nullptr;
    fs::path dir(kws_dir);
    if (!fs::is_directory(dir) || !fs::is_regular_file(keywords_file)) return nullptr;

    std::string tokens = (dir / "tokens.txt").string();
    std::string encoder = pick_onnx_file(dir, "encoder-epoch-12-avg-2-chunk-16-left-64", false);
    std::string decoder = pick_onnx_file(dir, "decoder-epoch-12-avg-2-chunk-16-left-64", false);
    std::string joiner = pick_onnx_file(dir, "joiner-epoch-12-avg-2-chunk-16-left-64", false);
    if (!fs::is_regular_file(tokens) || encoder.empty() || decoder.empty() || joiner.empty()) {
        return nullptr;
    }

    // Prevent OpenMP/ONNXRuntime worker threads from busy-spinning at 100% CPU while idle.
    setenv("OMP_WAIT_POLICY", "PASSIVE", 1);
    setenv("OMP_NUM_THREADS", "1", 1);

    auto *h = new NavoxWakeHandle();
    h->sample_rate = sample_rate > 0 ? sample_rate : 16000;
    if (!h->sym.load(sherpa_capi_so)) {
        delete h;
        return nullptr;
    }

    SherpaOnnxKeywordSpotterConfig kcfg{};
    std::memset(&kcfg, 0, sizeof(kcfg));
    kcfg.feat_config.sample_rate = h->sample_rate;
    kcfg.feat_config.feature_dim = 80;
    kcfg.model_config.transducer.encoder = encoder.c_str();
    kcfg.model_config.transducer.decoder = decoder.c_str();
    kcfg.model_config.transducer.joiner = joiner.c_str();
    kcfg.model_config.tokens = tokens.c_str();
    kcfg.model_config.num_threads = 1;
    kcfg.model_config.provider = "cpu";
    kcfg.max_active_paths = 4;
    kcfg.num_trailing_blanks = 1;
    kcfg.keywords_score = 1.8f;
    kcfg.keywords_threshold = 0.14f;
    kcfg.keywords_file = keywords_file;

    h->kws = h->sym.create_kws(&kcfg);
    if (!h->kws) {
        h->sym.unload();
        delete h;
        return nullptr;
    }
    h->kws_stream = h->sym.create_kws_stream(h->kws);

    if (silero_vad_onnx && fs::is_regular_file(silero_vad_onnx) && h->sym.create_vad) {
        SherpaOnnxVadModelConfig vcfg{};
        std::memset(&vcfg, 0, sizeof(vcfg));
        vcfg.silero_vad.model = silero_vad_onnx;
        vcfg.silero_vad.threshold = 0.35f;
        vcfg.silero_vad.min_silence_duration = 0.40f;
        vcfg.silero_vad.min_speech_duration = 0.10f;
        vcfg.silero_vad.max_speech_duration = 12.0f;
        vcfg.silero_vad.window_size = 512;
        vcfg.sample_rate = h->sample_rate;
        vcfg.num_threads = 1;
        vcfg.provider = "cpu";
        h->vad = h->sym.create_vad(&vcfg, 60.0f);
    }

    std::string enc_i8 = pick_onnx_file(dir, "encoder-epoch-12-avg-2-chunk-16-left-64", true);
    std::string dec_i8 = pick_onnx_file(dir, "decoder-epoch-12-avg-2-chunk-16-left-64", true);
    std::string joi_i8 = pick_onnx_file(dir, "joiner-epoch-12-avg-2-chunk-16-left-64", true);
    if (!enc_i8.empty() && !dec_i8.empty() && !joi_i8.empty() && h->sym.create_asr) {
        SherpaOnnxOnlineRecognizerConfig acfg{};
        std::memset(&acfg, 0, sizeof(acfg));
        acfg.feat_config.sample_rate = h->sample_rate;
        acfg.feat_config.feature_dim = 80;
        acfg.model_config.transducer.encoder = enc_i8.c_str();
        acfg.model_config.transducer.decoder = dec_i8.c_str();
        acfg.model_config.transducer.joiner = joi_i8.c_str();
        acfg.model_config.tokens = tokens.c_str();
        acfg.model_config.num_threads = 1;
        acfg.model_config.provider = "cpu";
        acfg.decoding_method = "greedy_search";
        h->asr = h->sym.create_asr(&acfg);
    }
    return h;
}

void navox_wake_destroy(NavoxWakeHandle *h) {
    if (!h) return;
    {
        std::lock_guard<std::mutex> lock(h->mu);
        if (h->kws_stream && h->sym.destroy_asr_stream) h->sym.destroy_asr_stream(h->kws_stream);
        if (h->kws && h->sym.destroy_kws) h->sym.destroy_kws(h->kws);
        if (h->vad && h->sym.destroy_vad) h->sym.destroy_vad(h->vad);
        if (h->asr && h->sym.destroy_asr) h->sym.destroy_asr(h->asr);
    }
    h->sym.unload();
    delete h;
}

void navox_wake_reset(NavoxWakeHandle *h) {
    if (!h) return;
    std::lock_guard<std::mutex> lock(h->mu);
    if (h->kws && h->kws_stream && h->sym.destroy_asr_stream) {
        h->sym.destroy_asr_stream(h->kws_stream);
        h->kws_stream = h->sym.create_kws_stream(h->kws);
    }
    if (h->vad && h->sym.vad_reset) {
        h->sym.vad_reset(h->vad);
    }
    h->vad_buf.clear();
    h->pre_roll.clear();
    h->speech_f32.clear();
    h->speech_i16.clear();
    h->speech_open = false;
    h->vad_hangover_until = 0.0;
}

int navox_wake_process_pcm16(
    NavoxWakeHandle *h,
    const int16_t *pcm16,
    int num_samples,
    int *out_speech_ended,
    int16_t **out_segment_pcm16,
    int *out_segment_samples,
    char **out_keyword,
    char **out_asr_text
) {
    if (out_speech_ended) *out_speech_ended = 0;
    if (out_segment_pcm16) *out_segment_pcm16 = nullptr;
    if (out_segment_samples) *out_segment_samples = 0;
    if (out_keyword) *out_keyword = nullptr;
    if (out_asr_text) *out_asr_text = nullptr;
    if (!h || !pcm16 || num_samples <= 0 || !h->kws || !h->kws_stream) return -1;

    std::lock_guard<std::mutex> lock(h->mu);
    std::vector<float> f32(static_cast<size_t>(num_samples));
    for (int i = 0; i < num_samples; ++i) {
        f32[size_t(i)] = float(pcm16[i]) / 32768.0f;
    }

    if (!h->vad) {
        h->sym.asr_accept(h->kws_stream, h->sample_rate, f32.data(), num_samples);
        std::string kw = decode_kws_ready_locked(h);
        if (!kw.empty() && out_keyword) {
            *out_keyword = dup_cstr(kw);
            return 1;
        }
        return 0;
    }

    h->vad_buf.insert(h->vad_buf.end(), f32.begin(), f32.end());
    size_t consumed = 0;
    while (h->vad_buf.size() - consumed >= 512) {
        h->sym.vad_accept(h->vad, h->vad_buf.data() + consumed, 512);
        consumed += 512;
    }
    if (consumed > 0) {
        h->vad_buf.erase(h->vad_buf.begin(), h->vad_buf.begin() + ptrdiff_t(consumed));
    }
    while (!h->sym.vad_empty(h->vad)) {
        h->sym.vad_pop(h->vad);
    }

    const double now = now_sec();
    const bool speech_now = (h->sym.vad_detected(h->vad) != 0);
    if (speech_now) {
        h->vad_hangover_until = now + 0.70;
    }

    if (speech_now || now < h->vad_hangover_until) {
        if (!h->speech_open) {
            h->speech_open = true;
            h->speech_f32.clear();
            h->speech_i16.clear();
            for (const auto &pre : h->pre_roll) {
                h->sym.asr_accept(h->kws_stream, h->sample_rate, pre.data(), int32_t(pre.size()));
                h->speech_f32.insert(h->speech_f32.end(), pre.begin(), pre.end());
                for (float v : pre) {
                    h->speech_i16.push_back(int16_t(std::clamp(int(v * 32767.0f), -32768, 32767)));
                }
            }
            h->pre_roll.clear();
        }
        h->sym.asr_accept(h->kws_stream, h->sample_rate, f32.data(), num_samples);
        if (h->speech_f32.size() < size_t(h->sample_rate * 4)) {
            h->speech_f32.insert(h->speech_f32.end(), f32.begin(), f32.end());
            h->speech_i16.insert(h->speech_i16.end(), pcm16, pcm16 + num_samples);
        }
        std::string kw = decode_kws_ready_locked(h);
        if (!kw.empty()) {
            if (out_keyword) *out_keyword = dup_cstr(kw);
            if (out_segment_pcm16 && out_segment_samples && !h->speech_i16.empty()) {
                size_t bytes = h->speech_i16.size() * sizeof(int16_t);
                auto *seg = static_cast<int16_t *>(std::malloc(bytes));
                if (seg) {
                    std::memcpy(seg, h->speech_i16.data(), bytes);
                    *out_segment_pcm16 = seg;
                    *out_segment_samples = int(h->speech_i16.size());
                }
            }
            return 1;
        }
        return 0;
    }

    if (h->speech_open) {
        h->speech_open = false;
        std::vector<float> zeros(size_t(h->sample_rate * 4 / 5), 0.0f);
        h->sym.asr_accept(h->kws_stream, h->sample_rate, zeros.data(), int32_t(zeros.size()));
        h->sym.asr_finished(h->kws_stream);
        std::string kw = decode_kws_ready_locked(h);
        if (h->sym.destroy_asr_stream) {
            h->sym.destroy_asr_stream(h->kws_stream);
            h->kws_stream = h->sym.create_kws_stream(h->kws);
        }
        std::string asr_txt;
        if (kw.empty() && !h->speech_f32.empty()) {
            asr_txt = decode_asr_segment_locked(h, h->speech_f32);
        }
        if (out_speech_ended) *out_speech_ended = 1;
        if (!kw.empty() && out_keyword) *out_keyword = dup_cstr(kw);
        if (!asr_txt.empty() && out_asr_text) *out_asr_text = dup_cstr(asr_txt);
        if (out_segment_pcm16 && out_segment_samples && !h->speech_i16.empty()) {
            size_t bytes = h->speech_i16.size() * sizeof(int16_t);
            auto *seg = static_cast<int16_t *>(std::malloc(bytes));
            if (seg) {
                std::memcpy(seg, h->speech_i16.data(), bytes);
                *out_segment_pcm16 = seg;
                *out_segment_samples = int(h->speech_i16.size());
            }
        }
        h->speech_f32.clear();
        h->speech_i16.clear();
        return !kw.empty() ? 1 : 0;
    }

    if (h->pre_roll.size() >= 12) h->pre_roll.pop_front();
    h->pre_roll.push_back(std::move(f32));
    return 0;
}

}  // extern "C"
