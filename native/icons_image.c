#include <setjmp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <jpeglib.h>
#include <png.h>
#include <webp/decode.h>

enum { MAX_SIDE = 2048, THUMB = 256 };

// The caller owns this buffer even on decoder errors (including longjmp).
struct image {
    unsigned width, height;
    uint8_t *rgba;
};

static int allocate_pixels(struct image *im, unsigned w, unsigned h) {
    if (!w || !h || w > MAX_SIDE || h > MAX_SIDE) return 0;
    im->width = w;
    im->height = h;
    im->rgba = malloc(w * h * 4);
    return im->rgba != NULL;
}

struct input {
    const uint8_t *data;
    size_t left;
};

static void png_fail(png_structp png, const char *message) {
    (void)message;
    png_longjmp(png, 1);
}

static void png_take(png_structp png, png_bytep dest, size_t n) {
    struct input *src = png_get_io_ptr(png);
    if (n > src->left) png_error(png, "truncated image");
    memcpy(dest, src->data, n);
    src->data += n;
    src->left -= n;
}

static int read_png(struct image *im, const uint8_t *data, size_t len) {
    png_structp png = png_create_read_struct(PNG_LIBPNG_VER_STRING, NULL, png_fail, png_fail);
    if (!png) return 0;
    png_infop info = png_create_info_struct(png);
    if (!info) {
        png_destroy_read_struct(&png, NULL, NULL);
        return 0;
    }
    if (setjmp(png_jmpbuf(png))) {
        png_destroy_read_struct(&png, &info, NULL);
        return 0;
    }
    struct input src = {data, len};
    png_set_read_fn(png, &src, png_take);
    png_set_user_limits(png, MAX_SIDE, MAX_SIDE);
    // Never decompress text or profiles. Keep only structural chunks and tRNS.
    png_set_keep_unknown_chunks(png, PNG_HANDLE_CHUNK_NEVER, NULL, -1);
    png_set_crc_action(png, PNG_CRC_ERROR_QUIT, PNG_CRC_ERROR_QUIT);
    png_read_info(png, info);
    if (!allocate_pixels(im, png_get_image_width(png, info), png_get_image_height(png, info)))
        png_error(png, "invalid size");
    png_set_expand(png);
    png_set_strip_16(png);
    png_set_gray_to_rgb(png);
    png_set_add_alpha(png, 255, PNG_FILLER_AFTER);
    png_set_interlace_handling(png);
    png_read_update_info(png, info);
    if (png_get_rowbytes(png, info) != 4 * im->width) png_error(png, "invalid stride");
    png_bytep rows[MAX_SIDE];
    for (unsigned y = 0; y < im->height; ++y) rows[y] = im->rgba + y * im->width * 4;
    png_read_image(png, rows);
    png_read_end(png, NULL);
    png_destroy_read_struct(&png, &info, NULL);
    return src.left == 0;
}

static void jpeg_fail(j_common_ptr c) {
    longjmp(*(jmp_buf *)c->client_data, 1);
}

static void jpeg_message(j_common_ptr c, int level) {
    if (level < 0) jpeg_fail(c); // Includes synthetic EOI for truncated files.
}

static void jpeg_progress(j_common_ptr c) {
    if (((j_decompress_ptr)c)->input_scan_number > 100) jpeg_fail(c);
}

static int read_jpeg(struct image *im, const uint8_t *data, size_t len, j_decompress_ptr c) {
    struct jpeg_error_mgr errors;
    struct jpeg_progress_mgr progress = {.progress_monitor = jpeg_progress};
    jmp_buf jump;
    c->client_data = &jump;
    c->err = jpeg_std_error(&errors);
    errors.error_exit = jpeg_fail;
    errors.emit_message = jpeg_message;
    if (setjmp(jump)) {
        jpeg_destroy_decompress(c);
        return 0;
    }
    jpeg_create_decompress(c);
    c->progress = &progress;
    c->mem->max_memory_to_use = 16 * 1024 * 1024;
    jpeg_mem_src(c, data, len);
    if (jpeg_read_header(c, TRUE) != JPEG_HEADER_OK || !allocate_pixels(im, c->image_width, c->image_height))
        jpeg_fail((j_common_ptr)c);
    c->out_color_space = JCS_EXT_RGBA;
    if (!jpeg_start_decompress(c) || c->output_components != 4 ||
        c->output_width != im->width || c->output_height != im->height) jpeg_fail((j_common_ptr)c);
    while (c->output_scanline < im->height) {
        JSAMPROW row = im->rgba + 4 * im->width * c->output_scanline;
        if (jpeg_read_scanlines(c, &row, 1) != 1) jpeg_fail((j_common_ptr)c);
    }
    int ok = jpeg_finish_decompress(c) && c->src->bytes_in_buffer == 0;
    jpeg_destroy_decompress(c);
    return ok;
}

static int read_webp(struct image *im, const uint8_t *data, size_t len) {
    uint32_t size = data[4] | data[5] << 8 | data[6] << 16 | (uint32_t)data[7] << 24;
    WebPBitstreamFeatures f;
    if (size != len - 8 || WebPGetFeatures(data, len, &f) != VP8_STATUS_OK || f.has_animation ||
        !allocate_pixels(im, f.width, f.height)) return 0;
    return WebPDecodeRGBAInto(data, len, im->rgba, 4 * im->width * im->height, 4 * im->width) != NULL;
}

// Average each source rectangle when shrinking, repeat pixels when enlarging.
static uint32_t thumbnail(const struct image *im, uint8_t *out) {
    unsigned side = im->width > im->height ? im->width : im->height;
    unsigned w = (im->width * THUMB + side / 2) / side;
    unsigned h = (im->height * THUMB + side / 2) / side;
    if (!w) w = 1;
    if (!h) h = 1;
    for (unsigned y = 0; y < h; ++y) {
        unsigned y0 = y * im->height / h, y1 = (y + 1) * im->height / h;
        if (y0 == y1) ++y1;
        for (unsigned x = 0; x < w; ++x) {
            unsigned x0 = x * im->width / w, x1 = (x + 1) * im->width / w;
            if (x0 == x1) ++x1;
            unsigned sum[4] = {0}, count = (y1 - y0) * (x1 - x0);
            for (unsigned j = y0; j < y1; ++j) {
                const uint8_t *p = im->rgba + 4 * (j * im->width + x0);
                for (unsigned i = x0; i < x1; ++i)
                    for (unsigned k = 0; k < 4; ++k) sum[k] += *p++;
            }
            for (unsigned k = 0; k < 4; ++k) *out++ = (sum[k] + count / 2) / count;
        }
    }
    return (w << 16) | h;
}

// Blood slices carry their byte counts. Return width:height or zero on failure.
uint32_t vesper_icon_thumbnail(const uint8_t *data, size_t len, uint8_t *out, size_t capacity) {
    if (len < 12 || len > 2097152 || capacity < THUMB * THUMB * 4) return 0;
    struct image im = {0};
    int ok = 0;
    if (png_sig_cmp(data, 0, 8) == 0) ok = read_png(&im, data, len);
    else if (data[0] == 0xff && data[1] == 0xd8)
        ok = read_jpeg(&im, data, len, &(struct jpeg_decompress_struct){0});
    else if (!memcmp(data, "RIFF", 4) && !memcmp(data + 8, "WEBP", 4))
        ok = read_webp(&im, data, len);
    uint32_t result = ok ? thumbnail(&im, out) : 0;
    free(im.rgba);
    return result;
}
