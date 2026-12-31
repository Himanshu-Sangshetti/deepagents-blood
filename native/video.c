/* Video decoding and JPEG encoding for `read_file`, on FFmpeg and libjpeg: the calls PyAV and Pillow make.
 *
 * The libraries are loaded at run time, so the program needs none of them to start, and without their headers this file
 * builds as a stub. The bytes it is given are untrusted: nothing they name is ever opened.
 */
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#if !defined(DEEPAGENTS_NO_FFMPEG) && defined(__linux__) && __has_include(<libavformat/avformat.h>) && \
    __has_include(<libavcodec/avcodec.h>) && __has_include(<libswscale/swscale.h>) && __has_include(<jpeglib.h>)
#define DV_BUILT 1
#else
#define DV_BUILT 0
#endif

#if DV_BUILT

#include <dlfcn.h>
#include <math.h>
#include <pthread.h>
#include <setjmp.h>
#include <stdio.h>

#include <jpeglib.h>
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/avutil.h>
#include <libavutil/pixdesc.h>
#include <libswscale/swscale.h>

#define DV_STRINGIFY(x) #x
#define DV_TEXT(x) DV_STRINGIFY(x)
#if JPEG_LIB_VERSION >= 80
#define DV_JPEG_SONAME "libjpeg.so.8"
#elif JPEG_LIB_VERSION >= 70
#define DV_JPEG_SONAME "libjpeg.so.7"
#else
#define DV_JPEG_SONAME "libjpeg.so.62"
#endif

#define DV_IO_BUFFER 32768
/* The containers and bare streams that hold their own media. A demuxer for a playlist or a manifest, such as DASH's,
 * opens what the file names by its own means, so no other is tried. */
#define DV_DEMUXERS \
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mpegts,mpeg,mpegvideo,avi,flv,asf,gif,ogg,mjpeg,h264,hevc,av1,ivf,m4v,obu," \
    "nut,mxf,wtv,dv,rm,swf,yuv4mpegpipe,apng,png_pipe,jpeg_pipe,webp_pipe,bmp_pipe,tiff_pipe"
/* No one allocation of FFmpeg's is larger: a frame of `DV_MAX_PIXELS` at eight bytes a pixel. It also covers the
 * decoders FFmpeg opens for streams it finds late, which `max_pixels` does not reach. */
#define DV_MAX_ALLOC ((size_t)DV_MAX_PIXELS * 8)
/* No decoder allocates a larger frame. Reading refuses a side over 4096 before it converts one. */
#define DV_MAX_PIXELS (8192 * 8192)

#define DV_AVUTIL(f) f(av_calloc) f(av_malloc) f(av_max_alloc) f(av_free) f(av_freep) f(av_dict_set) f(av_dict_free) f(av_strerror) f(av_log_set_level) \
    f(av_frame_alloc) f(av_frame_free) f(av_frame_unref) f(av_strdup)
#define DV_AVCODEC(f) f(avcodec_find_decoder) f(avcodec_alloc_context3) f(avcodec_free_context) f(avcodec_parameters_to_context) \
    f(avcodec_open2) f(avcodec_send_packet) f(avcodec_receive_frame) f(avcodec_flush_buffers) f(av_packet_alloc) \
    f(av_packet_free) f(av_packet_unref)
#define DV_AVFORMAT(f) f(avformat_alloc_context) f(avformat_open_input) f(avformat_find_stream_info) f(avformat_close_input) \
    f(avformat_free_context) f(avio_alloc_context) f(av_read_frame) f(av_seek_frame)
#define DV_SWSCALE(f) f(sws_getContext) f(sws_freeContext) f(sws_scale) f(sws_getCoefficients) f(sws_setColorspaceDetails)
#define DV_JPEG(f) f(jpeg_std_error) f(jpeg_CreateCompress) f(jpeg_destroy_compress) f(jpeg_mem_dest) f(jpeg_set_defaults) \
    f(jpeg_set_quality) f(jpeg_start_compress) f(jpeg_write_scanlines) f(jpeg_finish_compress)

#define DV_DECLARE(name) static __typeof__(name) *p_##name;
DV_AVUTIL(DV_DECLARE)
DV_AVCODEC(DV_DECLARE)
DV_AVFORMAT(DV_DECLARE)
DV_SWSCALE(DV_DECLARE)
DV_JPEG(DV_DECLARE)

static pthread_once_t dv_once = PTHREAD_ONCE_INIT;
static int dv_loaded;

static void dv_load(void) {
    void *util = dlopen("libavutil.so." DV_TEXT(LIBAVUTIL_VERSION_MAJOR), RTLD_NOW | RTLD_LOCAL);
    void *codec = dlopen("libavcodec.so." DV_TEXT(LIBAVCODEC_VERSION_MAJOR), RTLD_NOW | RTLD_LOCAL);
    void *format = dlopen("libavformat.so." DV_TEXT(LIBAVFORMAT_VERSION_MAJOR), RTLD_NOW | RTLD_LOCAL);
    void *scale = dlopen("libswscale.so." DV_TEXT(LIBSWSCALE_VERSION_MAJOR), RTLD_NOW | RTLD_LOCAL);
    void *jpeg = dlopen(DV_JPEG_SONAME, RTLD_NOW | RTLD_LOCAL);
    int missing = !util || !codec || !format || !scale || !jpeg;
    if (missing) return;
#define DV_FIND(lib, name) \
    p_##name = (__typeof__(p_##name))dlsym(lib, #name); \
    missing |= !p_##name;
#define DV_UTIL(name) DV_FIND(util, name)
#define DV_CODEC(name) DV_FIND(codec, name)
#define DV_FORMAT(name) DV_FIND(format, name)
#define DV_SCALE(name) DV_FIND(scale, name)
#define DV_JPG(name) DV_FIND(jpeg, name)
    DV_AVUTIL(DV_UTIL)
    DV_AVCODEC(DV_CODEC)
    DV_AVFORMAT(DV_FORMAT)
    DV_SWSCALE(DV_SCALE)
    DV_JPEG(DV_JPG)
    if (missing) return;
    /* PyAV keeps FFmpeg quiet. */
    p_av_log_set_level(AV_LOG_QUIET);
    p_av_max_alloc(DV_MAX_ALLOC);
    dv_loaded = 1;
}

enum { DV_OK = 0, DV_OPEN_FAILED = 1, DV_NO_VIDEO = 2, DV_FAILED = 3 };

struct dv {
    uint8_t *data;
    size_t len, pos;
    AVIOContext *io;
    AVFormatContext *format;
    AVCodecContext *codec;
    AVPacket *packet;
    AVFrame *frame;
    int stream;
    int status;
    /* The packet source is spent and the decoder has been told. */
    int flushed, done;
    /* The decoder may still hold frames of the last packet, and whether it has given one. */
    int draining, gave;
    uint8_t *jpeg;
    unsigned long jpeg_len;
    char error[256];
};

/* `str()` of the PyAV error for `code`. */
static void dv_fail(struct dv *d, int code, const char *context) {
    char text[AV_ERROR_MAX_STRING_SIZE] = {0};
    p_av_strerror(code, text, sizeof text);
    snprintf(d->error, sizeof d->error, "[Errno %d] %s: '%s'", -code, text, context);
}

static int dv_read(void *opaque, uint8_t *buf, int size) {
    struct dv *d = opaque;
    if (size <= 0 || d->pos >= d->len) return AVERROR_EOF;
    size_t n = d->len - d->pos;
    if (n > (size_t)size) n = (size_t)size;
    memcpy(buf, d->data + d->pos, n);
    d->pos += n;
    return (int)n;
}

/* `io.BytesIO.seek` as PyAV calls it, which does not say how large the file is. */
static int64_t dv_seek_bytes(void *opaque, int64_t offset, int whence) {
    struct dv *d = opaque;
    if (whence == AVSEEK_SIZE) return -1;
    whence &= ~AVSEEK_FORCE;
    int64_t base = whence == SEEK_SET ? 0 : whence == SEEK_CUR ? (int64_t)d->pos : whence == SEEK_END ? (int64_t)d->len : -1;
    if (base < 0 || offset > INT64_MAX - base) return AVERROR(EINVAL);
    int64_t to = base + offset;
    if (to < 0) {
        if (whence == SEEK_SET) return AVERROR(EINVAL);
        to = 0;
    }
    d->pos = (size_t)to;
    return to;
}

/* A playlist or a reference inside the file names another one: it is not opened. */
static int dv_refuse(AVFormatContext *s, AVIOContext **pb, const char *url, int flags, AVDictionary **options) {
    (void)s, (void)pb, (void)url, (void)flags, (void)options;
    return AVERROR(EPERM);
}

/* `avformat_find_stream_info`, whose own decoders get the same limit as ours. */
static int dv_stream_info(AVFormatContext *format) {
    unsigned n = format->nb_streams;
    AVDictionary **options = n ? p_av_calloc(n, sizeof *options) : NULL;
    if (n && !options) return AVERROR(ENOMEM);
    char limit[32];
    snprintf(limit, sizeof limit, "%d", DV_MAX_PIXELS);
    for (unsigned i = 0; i < n; i++) p_av_dict_set(&options[i], "max_pixels", limit, 0);
    int ret = p_avformat_find_stream_info(format, options);
    for (unsigned i = 0; i < n; i++) p_av_dict_free(&options[i]);
    p_av_free(options);
    return ret;
}

static void dv_start(struct dv *d) {
    d->status = DV_OPEN_FAILED;
    uint8_t *buffer = p_av_malloc(DV_IO_BUFFER);
    d->format = p_avformat_alloc_context();
    d->packet = p_av_packet_alloc();
    d->frame = p_av_frame_alloc();
    if (buffer) d->io = p_avio_alloc_context(buffer, DV_IO_BUFFER, 0, d, dv_read, NULL, dv_seek_bytes);
    if (!d->io || !d->format || !d->packet || !d->frame) {
        if (!d->io) p_av_free(buffer);
        dv_fail(d, AVERROR(ENOMEM), "<none>");
        return;
    }
    d->io->seekable = AVIO_SEEKABLE_NORMAL;
    d->io->max_packet_size = DV_IO_BUFFER;
    d->format->pb = d->io;
    d->format->flags |= AVFMT_FLAG_GENPTS;
    d->format->io_open = dv_refuse;
    AVDictionary *options = NULL;
    p_av_dict_set(&options, "protocol_whitelist", "none", 0);
    p_av_dict_set(&options, "format_whitelist", DV_DEMUXERS, 0);
    int ret = p_avformat_open_input(&d->format, "", NULL, &options);
    p_av_dict_free(&options);
    /* A demuxer that is not listed: to the caller, not a video. */
    if (ret == AVERROR(EINVAL)) ret = AVERROR_INVALIDDATA;
    if (ret >= 0) ret = dv_stream_info(d->format);
    if (ret < 0) {
        dv_fail(d, ret, "<none>");
        return;
    }
    d->status = DV_NO_VIDEO;
    d->stream = -1;
    for (unsigned i = 0; i < d->format->nb_streams && d->stream < 0; i++)
        if (d->format->streams[i]->codecpar->codec_type == AVMEDIA_TYPE_VIDEO) d->stream = (int)i;
    if (d->stream < 0) return;
    d->status = DV_OK;
}

static int dv_open_codec(struct dv *d) {
    if (d->codec) return 1;
    AVStream *stream = d->format->streams[d->stream];
    const AVCodec *decoder = p_avcodec_find_decoder(stream->codecpar->codec_id);
    if (!decoder) {
        snprintf(d->error, sizeof d->error, "cannot decode unknown codec");
        return 0;
    }
    d->codec = p_avcodec_alloc_context3(decoder);
    int ret = d->codec ? p_avcodec_parameters_to_context(d->codec, stream->codecpar) : AVERROR(ENOMEM);
    if (ret >= 0) {
        d->codec->pkt_timebase = stream->time_base;
        d->codec->thread_count = 0;
        d->codec->thread_type = FF_THREAD_SLICE;
        d->codec->max_pixels = DV_MAX_PIXELS;
        ret = p_avcodec_open2(d->codec, decoder, NULL);
    }
    if (ret < 0) {
        dv_fail(d, ret, "avcodec_open2()");
        p_avcodec_free_context(&d->codec);
        return 0;
    }
    return 1;
}

int32_t deepagents_video_available(void) {
    pthread_once(&dv_once, dv_load);
    return dv_loaded;
}

/* A handle for a copy of `data`, or 0 without the libraries or the memory for it. */
uint64_t deepagents_video_open(const uint8_t *data, size_t len) {
    if (!deepagents_video_available()) return 0;
    struct dv *d = calloc(1, sizeof *d);
    if (!d) return 0;
    d->data = malloc(len ? len : 1);
    if (!d->data) {
        free(d);
        return 0;
    }
    if (len) memcpy(d->data, data, len);
    d->len = len;
    dv_start(d);
    return (uint64_t)(uintptr_t)d;
}

static struct dv *dv_of(uint64_t handle) { return (struct dv *)(uintptr_t)handle; }

int32_t deepagents_video_status(uint64_t handle) { return dv_of(handle)->status; }

size_t deepagents_video_error(uint64_t handle, uint8_t *out, size_t cap) {
    size_t n = strlen(dv_of(handle)->error);
    if (n > cap) n = cap;
    memcpy(out, dv_of(handle)->error, n);
    return n;
}

/* The video stream's time base and start; `INT64_MIN` for no start. */
void deepagents_video_info(uint64_t handle, int64_t *num, int64_t *den, int64_t *start) {
    AVStream *stream = dv_of(handle)->format->streams[dv_of(handle)->stream];
    *num = stream->time_base.num;
    *den = stream->time_base.den;
    *start = stream->start_time == AV_NOPTS_VALUE ? INT64_MIN : stream->start_time;
}

int32_t deepagents_video_seek(uint64_t handle, int64_t pts) {
    struct dv *d = dv_of(handle);
    int ret = p_av_seek_frame(d->format, d->stream, pts, AVSEEK_FLAG_BACKWARD);
    if (ret < 0) {
        dv_fail(d, ret, "<none>");
        return -1;
    }
    if (d->codec) p_avcodec_flush_buffers(d->codec);
    return 0;
}

/* The next decoded frame: 1 with it, 0 at the end, -1 on an error. */
int32_t deepagents_video_next(uint64_t handle, int64_t *pts, int64_t *width, int64_t *height) {
    struct dv *d = dv_of(handle);
    for (;;) {
        if (d->draining) {
            p_av_frame_unref(d->frame);
            int ret = p_avcodec_receive_frame(d->codec, d->frame);
            if (ret >= 0) {
                d->gave = 1;
                *pts = d->frame->pts == AV_NOPTS_VALUE ? INT64_MIN : d->frame->pts;
                *width = d->frame->width;
                *height = d->frame->height;
                return 1;
            }
            d->draining = 0;
            /* PyAV keeps the frames it has when a later one is bad. */
            if (ret != AVERROR(EAGAIN) && ret != AVERROR_EOF && !(ret == AVERROR_INVALIDDATA && d->gave)) {
                dv_fail(d, ret, "avcodec_receive_frame()");
                return -1;
            }
        }
        if (d->done) return 0;
        p_av_packet_unref(d->packet);
        int ret = p_av_read_frame(d->format, d->packet);
        if (ret == AVERROR_EOF) {
            d->done = 1;
        } else if (ret < 0) {
            dv_fail(d, ret, "<none>");
            return -1;
        } else if (d->packet->stream_index != d->stream) {
            continue;
        }
        if (!dv_open_codec(d)) return -1;
        ret = p_avcodec_send_packet(d->codec, d->done ? NULL : d->packet);
        if (ret < 0) {
            dv_fail(d, ret, "avcodec_send_packet()");
            return -1;
        }
        d->draining = 1;
        d->gave = 0;
    }
}

/* The frame as RGB, converted as PyAV's `to_image` does. */
static uint8_t *dv_rgb(const AVFrame *frame) {
    int w = frame->width, h = frame->height;
    size_t stride = ((size_t)w * 3 + 63) & ~(size_t)63;
    uint8_t *aligned = NULL;
    /* swscale's vector code writes past the end of a row. */
    if (posix_memalign((void **)&aligned, 64, stride * (size_t)h + 64)) return NULL;
    struct SwsContext *sws = p_sws_getContext(w, h, frame->format, w, h, AV_PIX_FMT_RGB24, SWS_BILINEAR, NULL, NULL, NULL);
    if (!sws) {
        free(aligned);
        return NULL;
    }
    int space = frame->colorspace;
    if (space != 1 && space != 4 && space != 7 && space != 9) space = SWS_CS_DEFAULT;
    int full = frame->color_range == AVCOL_RANGE_JPEG || frame->format == AV_PIX_FMT_YUVJ420P || frame->format == AV_PIX_FMT_YUVJ422P ||
               frame->format == AV_PIX_FMT_YUVJ444P || frame->format == AV_PIX_FMT_YUVJ440P;
    p_sws_setColorspaceDetails(sws, p_sws_getCoefficients(space), full, p_sws_getCoefficients(SWS_CS_DEFAULT), 1, 0, 1 << 16, 1 << 16);
    uint8_t *planes[4] = {aligned, NULL, NULL, NULL};
    int strides[4] = {(int)stride, 0, 0, 0};
    int rows = p_sws_scale(sws, (const uint8_t *const *)frame->data, frame->linesize, 0, h, planes, strides);
    p_sws_freeContext(sws);
    uint8_t *rgb = rows == h ? malloc((size_t)w * 3 * (size_t)h) : NULL;
    if (rgb)
        for (int y = 0; y < h; y++) memcpy(rgb + (size_t)y * w * 3, aligned + (size_t)y * stride, (size_t)w * 3);
    free(aligned);
    return rgb;
}

/* Pillow's `ImagingResample` with its Lanczos filter, for 8 bit RGB: one pass for each direction. */
#define DV_PRECISION 22

static double dv_sinc(double x) {
    if (x == 0.0) return 1.0;
    x *= M_PI;
    return sin(x) / x;
}

static double dv_lanczos(double x) { return -3.0 <= x && x < 3.0 ? dv_sinc(x) * dv_sinc(x / 3) : 0.0; }

static int dv_coefficients(int in, int out, int *taps, int **bounds, int32_t **weights) {
    double scale = (double)in / out, filterscale = scale < 1.0 ? 1.0 : scale;
    double support = 3.0 * filterscale, inverse = 1.0 / filterscale;
    int size = (int)ceil(support) * 2 + 1;
    *taps = size;
    *bounds = malloc((size_t)out * 2 * sizeof **bounds);
    *weights = calloc((size_t)out * size, sizeof **weights);
    double *k = malloc((size_t)size * sizeof *k);
    if (!*bounds || !*weights || !k) {
        free(k);
        return 0;
    }
    for (int i = 0; i < out; i++) {
        double center = (i + 0.5) * scale, total = 0.0;
        int first = (int)(center - support + 0.5), end = (int)(center + support + 0.5);
        if (first < 0) first = 0;
        if (end > in) end = in;
        int count = end - first;
        if (count > size) count = size;
        for (int x = 0; x < count; x++) {
            k[x] = dv_lanczos((x + first - center + 0.5) * inverse);
            total += k[x];
        }
        for (int x = 0; x < count; x++) {
            double w = total != 0.0 ? k[x] / total : k[x];
            (*weights)[(size_t)i * size + x] = (int32_t)((w < 0 ? -0.5 : 0.5) + w * (1 << DV_PRECISION));
        }
        (*bounds)[i * 2] = first;
        (*bounds)[i * 2 + 1] = count;
    }
    free(k);
    return 1;
}

static uint8_t dv_clip(int32_t v) {
    v >>= DV_PRECISION;
    return v < 0 ? 0 : v > 255 ? 255 : (uint8_t)v;
}

/* `rgb` of `w` by `h` resampled along one side, to `tw` by `h` or `w` by `th`. */
static uint8_t *dv_resample(const uint8_t *rgb, int w, int h, int to, int across) {
    int taps = 0, *bounds = NULL;
    int32_t *weights = NULL;
    int ow = across ? to : w, oh = across ? h : to;
    uint8_t *out = malloc((size_t)ow * 3 * (size_t)oh);
    if (out && dv_coefficients(across ? w : h, to, &taps, &bounds, &weights)) {
        size_t step = across ? 3 : (size_t)w * 3;
        for (int y = 0; y < oh; y++) {
            for (int x = 0; x < ow; x++) {
                int i = across ? x : y;
                const int32_t *k = weights + (size_t)i * taps;
                const uint8_t *from = rgb + (across ? (size_t)y * w * 3 + (size_t)bounds[i * 2] * 3 : (size_t)bounds[i * 2] * w * 3 + (size_t)x * 3);
                for (int c = 0; c < 3; c++) {
                    int32_t sum = 1 << (DV_PRECISION - 1);
                    for (int n = 0; n < bounds[i * 2 + 1]; n++) sum += from[(size_t)n * step + c] * k[n];
                    out[((size_t)y * ow + x) * 3 + c] = dv_clip(sum);
                }
            }
        }
    } else {
        free(out);
        out = NULL;
    }
    free(bounds);
    free(weights);
    return out;
}

struct dv_jpeg_error {
    struct jpeg_error_mgr base;
    jmp_buf back;
};

static void dv_jpeg_exit(j_common_ptr c) { longjmp(((struct dv_jpeg_error *)c->err)->back, 1); }

static void dv_jpeg_quiet(j_common_ptr c) { (void)c; }

/* `Image.save(format="JPEG", quality=85)`. */
static int dv_compress(struct dv *d, const uint8_t *rgb, int w, int h) {
    struct jpeg_compress_struct c;
    struct dv_jpeg_error error;
    memset(&c, 0, sizeof c);
    c.err = p_jpeg_std_error(&error.base);
    error.base.error_exit = dv_jpeg_exit;
    error.base.output_message = dv_jpeg_quiet;
    free(d->jpeg);
    d->jpeg = NULL;
    d->jpeg_len = 0;
    if (setjmp(error.back)) {
        p_jpeg_destroy_compress(&c);
        return 0;
    }
    p_jpeg_CreateCompress(&c, JPEG_LIB_VERSION, sizeof c);
    p_jpeg_mem_dest(&c, &d->jpeg, &d->jpeg_len);
    c.image_width = (JDIMENSION)w;
    c.image_height = (JDIMENSION)h;
    c.input_components = 3;
    c.in_color_space = JCS_RGB;
    p_jpeg_set_defaults(&c);
    p_jpeg_set_quality(&c, 85, TRUE);
    p_jpeg_start_compress(&c, TRUE);
    while (c.next_scanline < c.image_height) {
        JSAMPROW row = (JSAMPROW)(rgb + (size_t)c.next_scanline * w * 3);
        p_jpeg_write_scanlines(&c, &row, 1);
    }
    p_jpeg_finish_compress(&c);
    p_jpeg_destroy_compress(&c);
    return 1;
}

/* The size of the last frame. */
void deepagents_video_size(uint64_t handle, int64_t *width, int64_t *height) {
    *width = dv_of(handle)->frame->width;
    *height = dv_of(handle)->frame->height;
}

/* The last frame as a JPEG of `to_width` by `to_height`: its length, or -1. */
int64_t deepagents_video_encode(uint64_t handle, int64_t to_width, int64_t to_height) {
    struct dv *d = dv_of(handle);
    int w = d->frame->width, h = d->frame->height;
    snprintf(d->error, sizeof d->error, "cannot convert the frame");
    if (w <= 0 || h <= 0 || w > 8192 || h > 8192 || to_width <= 0 || to_height <= 0 || to_width > w || to_height > h) return -1;
    uint8_t *rgb = dv_rgb(d->frame);
    if (rgb && to_width != w) {
        uint8_t *next = dv_resample(rgb, w, h, (int)to_width, 1);
        free(rgb);
        rgb = next;
    }
    if (rgb && to_height != h) {
        uint8_t *next = dv_resample(rgb, (int)to_width, h, (int)to_height, 0);
        free(rgb);
        rgb = next;
    }
    int made = rgb && dv_compress(d, rgb, (int)to_width, (int)to_height);
    free(rgb);
    return made ? (int64_t)d->jpeg_len : -1;
}

size_t deepagents_video_jpeg(uint64_t handle, uint8_t *out, size_t cap) {
    struct dv *d = dv_of(handle);
    size_t n = d->jpeg_len < cap ? d->jpeg_len : cap;
    if (n) memcpy(out, d->jpeg, n);
    return n;
}

void deepagents_video_close(uint64_t handle) {
    struct dv *d = dv_of(handle);
    if (d->codec) p_avcodec_free_context(&d->codec);
    if (d->format) p_avformat_close_input(&d->format);
    if (d->io) {
        p_av_freep(&d->io->buffer);
        p_av_freep(&d->io);
    }
    if (d->packet) p_av_packet_free(&d->packet);
    if (d->frame) p_av_frame_free(&d->frame);
    free(d->jpeg);
    free(d->data);
    free(d);
}

#else

int32_t deepagents_video_available(void) { return 0; }
uint64_t deepagents_video_open(const uint8_t *data, size_t len) { (void)data, (void)len; return 0; }
int32_t deepagents_video_status(uint64_t handle) { (void)handle; return 1; }
size_t deepagents_video_error(uint64_t handle, uint8_t *out, size_t cap) { (void)handle, (void)out, (void)cap; return 0; }
void deepagents_video_info(uint64_t handle, int64_t *num, int64_t *den, int64_t *start) { (void)handle; *num = 0, *den = 0, *start = INT64_MIN; }
int32_t deepagents_video_seek(uint64_t handle, int64_t pts) { (void)handle, (void)pts; return -1; }
int32_t deepagents_video_next(uint64_t handle, int64_t *pts, int64_t *width, int64_t *height) {
    (void)handle;
    *pts = INT64_MIN, *width = 0, *height = 0;
    return -1;
}
void deepagents_video_size(uint64_t handle, int64_t *width, int64_t *height) { (void)handle; *width = 0, *height = 0; }
int64_t deepagents_video_encode(uint64_t handle, int64_t to_width, int64_t to_height) { (void)handle, (void)to_width, (void)to_height; return -1; }
size_t deepagents_video_jpeg(uint64_t handle, uint8_t *out, size_t cap) { (void)handle, (void)out, (void)cap; return 0; }
void deepagents_video_close(uint64_t handle) { (void)handle; }

#endif
