/* The calls Blood makes of `native/video.c`, on each file named, for `fuzz_video.py` to run under the sanitizers. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

int32_t deepagents_video_available(void);
uint64_t deepagents_video_open(const uint8_t *data, size_t len);
int32_t deepagents_video_status(uint64_t handle);
size_t deepagents_video_error(uint64_t handle, uint8_t *out, size_t cap);
void deepagents_video_info(uint64_t handle, int64_t *num, int64_t *den, int64_t *start);
int32_t deepagents_video_seek(uint64_t handle, int64_t pts);
int32_t deepagents_video_next(uint64_t handle, int64_t *pts, int64_t *width, int64_t *height);
void deepagents_video_size(uint64_t handle, int64_t *width, int64_t *height);
int64_t deepagents_video_encode(uint64_t handle, int64_t to_width, int64_t to_height);
size_t deepagents_video_jpeg(uint64_t handle, uint8_t *out, size_t cap);
void deepagents_video_close(uint64_t handle);

static void encode(uint64_t h, int64_t width, int64_t height) {
    int64_t size = deepagents_video_encode(h, width, height);
    if (size < 0) return;
    uint8_t *out = malloc((size_t)size);
    if (out && deepagents_video_jpeg(h, out, (size_t)size) != (size_t)size) abort();
    free(out);
}

static void decode(const uint8_t *data, size_t len, int seek) {
    uint64_t h = deepagents_video_open(data, len);
    if (!h) return;
    uint8_t text[256];
    if (deepagents_video_status(h) == 0) {
        int64_t num, den, start, pts, width, height;
        deepagents_video_info(h, &num, &den, &start);
        if (seek) deepagents_video_seek(h, seek > 1 ? INT64_MAX / 2 : 3);
        for (int frames = 0; frames < 40 && deepagents_video_next(h, &pts, &width, &height) == 1; frames++) {
            deepagents_video_size(h, &width, &height);
            if (width <= 0 || height <= 0 || width > 4096 || height > 4096 || frames > 3) continue;
            encode(h, width, height);
            encode(h, (width + 2) / 3, (height + 2) / 3);
            encode(h, 1, height);
        }
    }
    deepagents_video_error(h, text, sizeof text);
    deepagents_video_close(h);
}

int main(int argc, char **argv) {
    if (!deepagents_video_available()) {
        puts("missing");
        return 0;
    }
    for (int i = 1; i < argc; i++) {
        FILE *file = fopen(argv[i], "rb");
        if (!file || fseek(file, 0, SEEK_END)) return 2;
        long len = ftell(file);
        rewind(file);
        uint8_t *data = malloc(len > 0 ? (size_t)len : 1);
        if (!data || fread(data, 1, (size_t)len, file) != (size_t)len) return 2;
        fclose(file);
        fprintf(stderr, "file %s\n", argv[i]);
        for (int seek = 0; seek < 3; seek++) decode(data, (size_t)len, seek);
        free(data);
    }
    puts("decoded");
    return 0;
}
