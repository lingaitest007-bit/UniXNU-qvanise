#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "nt01_soft_isp.h"
#include "nt01_cam_profile.h"

static void pack_raw10_pixel(uint8_t *row, uint32_t x, uint16_t val10)
{
    uint8_t *g = row + (x >> 2) * 5u;
    uint32_t r = x & 3u;
    uint32_t v = val10 & 0x3FFu;
    g[r] = (uint8_t)(v >> 2);
    g[4] = (uint8_t)((g[4] & ~(3u << (r * 2u))) | ((v & 3u) << (r * 2u)));
}

static void fill_uniform_bayer_raw10(
    uint8_t *buf, uint32_t w, uint32_t h, uint32_t stride,
    uint8_t bayer, uint16_t rVal, uint16_t gVal, uint16_t bVal)
{
    memset(buf, 0, (size_t)h * stride);
    for (uint32_t y = 0; y < h; y += 2u) {
        uint8_t *r0 = buf + (size_t)y * stride;
        uint8_t *r1 = buf + (size_t)(y + 1u) * stride;
        for (uint32_t x = 0; x < w; x += 2u) {
            uint16_t p00, p01, p10, p11;
            switch (bayer & 3u) {
            case 0: /* BGGR */
                p00 = bVal; p01 = gVal; p10 = gVal; p11 = rVal; break;
            case 1: /* GBRG */
                p00 = gVal; p01 = bVal; p10 = rVal; p11 = gVal; break;
            case 2: /* GRBG */
                p00 = gVal; p01 = rVal; p10 = bVal; p11 = gVal; break;
            default: /* RGGB */
                p00 = rVal; p01 = gVal; p10 = gVal; p11 = bVal; break;
            }
            pack_raw10_pixel(r0, x, p00);
            pack_raw10_pixel(r0, x + 1u, p01);
            pack_raw10_pixel(r1, x, p10);
            pack_raw10_pixel(r1, x + 1u, p11);
        }
    }
}

static void test_camera_profile(void)
{
    const Nt01DeviceCameraProfile *prof = nt01_active_camera_profile();
    assert(prof != NULL);
    assert(strcmp(prof->deviceName, "qvanise") == 0);
    assert(strcmp(prof->appleModelId, "J820") == 0);
    assert(prof->sensorCount == 2u);
    assert(strcmp(prof->sensors[0].name, "ov13b10") == 0);
    assert(prof->sensors[0].position == NT01_CAM_POS_BACK);
    assert(strcmp(prof->sensors[1].name, "ov20b40") == 0);
    assert(prof->sensors[1].position == NT01_CAM_POS_FRONT);
    printf("  [PASS] nt01_active_camera_profile metadata\n");
}

static void test_all_bayer_patterns_bgra_and_nv12(void)
{
    const uint32_t srcW = 64u, srcH = 48u;
    const uint32_t srcStride = (srcW / 4u) * 5u;
    const uint32_t dstW = 32u, dstH = 24u;
    uint8_t *raw = calloc(srcH, srcStride);
    uint8_t *bgra = calloc(dstH, dstW * 4u);
    uint8_t *yPlane = calloc(dstH, dstW);
    uint8_t *uvPlane = calloc(dstH / 2u, dstW);
    assert(raw && bgra && yPlane && uvPlane);

    for (uint8_t bayer = 0; bayer < 4u; ++bayer) {
        /* Pure red-dominant input after black level 64 */
        fill_uniform_bayer_raw10(raw, srcW, srcH, srcStride, bayer, 700u, 200u, 100u);
        Nt01IspState st;
        memset(&st, 0, sizeof(st));
        nt01_isp_process_bgra(raw, srcW, srcH, srcStride, bayer, 64u, bgra, dstW * 4u, dstW, dstH, &st);
        assert(st.initialized);
        assert(st.aeFrames == 1u);
        assert(st.avgGreen10 == 136u); /* 200 - 64 */
        /* Verify BGRA alpha=255 and R > G > B */
        uint8_t b = bgra[0], g = bgra[1], r = bgra[2], a = bgra[3];
        assert(a == 255u);
        assert(r > g && g > b);

        /* Also test NV12 path and aspect crop (wide dst 32x16 vs tall dst 16x24) */
        nt01_isp_process_nv12(raw, srcW, srcH, srcStride, bayer, 64u,
                              yPlane, dstW, uvPlane, dstW, dstW, dstH, &st, true);
        assert(st.aeFrames == 2u);
        assert(yPlane[0] > 0u);
        /* Red-dominant should yield V > 128 and U < 128 */
        assert(uvPlane[0] < 128u && uvPlane[1] > 128u);

        /* Non-matching aspect ratios to exercise both branches of compute_aspect_crop */
        nt01_isp_process_nv12(raw, srcW, srcH, srcStride, bayer, 64u,
                              yPlane, 32u, uvPlane, 32u, 32u, 12u, &st, false);
        nt01_isp_process_nv12(raw, srcW, srcH, srcStride, bayer, 64u,
                              yPlane, 16u, uvPlane, 16u, 16u, 24u, &st, false);
    }

    free(raw);
    free(bgra);
    free(yPlane);
    free(uvPlane);
    printf("  [PASS] RAW10 demosaic (all 4 Bayer patterns), crop, BGRA, NV12 & AWB\n");
}

static void test_ae_and_safety_guards(void)
{
    Nt01IspState st;
    nt01_isp_init(NULL); /* NULL safe */
    nt01_isp_init(&st);

    uint32_t outExp = 0, outGain = 0, outVts = 0;
    /* Safety guards: gainUnity==0 or NULL output pointers must not divide by zero or crash */
    st.aeFrames = 3u;
    st.avgGreen10 = 40u;
    assert(!nt01_isp_ae_update(&st, 500u, 100u, 1000u, 0u, 1600u, &outExp, &outGain, &outVts));
    assert(!nt01_isp_ae_update(&st, 500u, 100u, 1000u, 100u, 1600u, NULL, &outGain, &outVts));
    assert(!nt01_isp_ae_update(&st, 500u, 100u, 1000u, 100u, 1600u, &outExp, NULL, &outVts));
    assert(!nt01_isp_ae_update(&st, 500u, 100u, 1000u, 100u, 1600u, &outExp, &outGain, NULL));
    assert(!nt01_isp_ae_update(NULL, 500u, 100u, 1000u, 100u, 1600u, &outExp, &outGain, &outVts));

    /* Deadband 120..215 returns false */
    st.avgGreen10 = 160u;
    assert(!nt01_isp_ae_update(&st, 500u, 100u, 1000u, 100u, 1600u, &outExp, &outGain, &outVts));

    /* Non-multiple-of-3 frame returns false */
    st.aeFrames = 4u;
    st.avgGreen10 = 30u;
    assert(!nt01_isp_ae_update(&st, 500u, 100u, 1000u, 100u, 1600u, &outExp, &outGain, &outVts));

    /* Dark frame increases exposure */
    st.aeFrames = 6u;
    st.avgGreen10 = 40u;
    assert(nt01_isp_ae_update(&st, 500u, 100u, 2000u, 100u, 1600u, &outExp, &outGain, &outVts));
    assert(outExp > 500u && outGain == 100u && outVts == 2000u);

    /* Very dark frame saturates exposure at maxExp and raises gain (clamped to gainMax) */
    assert(nt01_isp_ae_update(&st, 1900u, 1500u, 2000u, 100u, 1600u, &outExp, &outGain, &outVts));
    assert(outExp == 1960u && outGain <= 1600u && outGain >= 100u);

    /* Bright frame decreases exposure (floor 16) */
    st.avgGreen10 = 600u;
    assert(nt01_isp_ae_update(&st, 500u, 100u, 2000u, 100u, 1600u, &outExp, &outGain, &outVts));
    assert(outExp < 500u && outExp >= 16u);

    /* Zero-dim, tiny src, and NULL buffer guards on process_nv12 / process_bgra */
    uint8_t dummy[64] = { 0 };
    nt01_isp_process_nv12(NULL, 8u, 8u, 10u, 0u, 0u, dummy, 8u, dummy, 8u, 8u, 8u, &st, false);
    nt01_isp_process_nv12(dummy, 1u, 8u, 10u, 0u, 0u, dummy, 8u, dummy, 8u, 8u, 8u, &st, false);
    nt01_isp_process_nv12(dummy, 8u, 1u, 10u, 0u, 0u, dummy, 8u, dummy, 8u, 8u, 8u, &st, false);
    nt01_isp_process_nv12(dummy, 8u, 8u, 10u, 0u, 0u, dummy, 8u, dummy, 8u, 0u, 8u, &st, false);
    nt01_isp_process_nv12(dummy, 8u, 8u, 10u, 0u, 0u, dummy, 8u, dummy, 8u, 8u, 0u, &st, false);
    nt01_isp_process_bgra(NULL, 8u, 8u, 10u, 0u, 0u, dummy, 32u, 8u, 8u, &st);
    nt01_isp_process_bgra(dummy, 1u, 8u, 10u, 0u, 0u, dummy, 32u, 8u, 8u, &st);
    nt01_isp_process_bgra(dummy, 8u, 8u, 10u, 0u, 0u, dummy, 32u, 0u, 8u, &st);
    nt01_isp_process_bgra(dummy, 8u, 8u, 10u, 0u, 0u, dummy, 32u, 8u, 0u, &st);

    printf("  [PASS] AE controller & NULL/zero-dim/gainUnity==0 safety guards\n");
}

int main(void)
{
    printf("Running nt01_soft_isp host test suite...\n");
    test_camera_profile();
    test_all_bayer_patterns_bgra_and_nv12();
    test_ae_and_safety_guards();
    printf("ALL nt01_soft_isp tests passed.\n");
    return 0;
}
