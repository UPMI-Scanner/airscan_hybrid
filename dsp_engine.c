#include <stdint.h>
#include <string.h>
#include <rtl-sdr.h>

int check_radio_count(void) {
    return (int)rtlsdr_get_device_count();
}

const char* get_radio_name(int index) {
    int count = (int)rtlsdr_get_device_count();
    if (index >= 0 && index < count) {
        const char* name = rtlsdr_get_device_name((uint32_t)index);
        return (name && name[0] != '\0') ? name : "Unknown Radio";
    }
    return "No Radio Found";
}

int get_radio_serial(int index, char* out_buf, int buf_len) {
    if (!out_buf || buf_len <= 0) return -1;
    out_buf[0] = '\0';
    int count = (int)rtlsdr_get_device_count();
    if (index < 0 || index >= count) return -1;

    char manufact[256] = {0};
    char product[256] = {0};
    char serial[256] = {0};
    if (rtlsdr_get_device_usb_strings((uint32_t)index, manufact, product, serial) == 0) {
        size_t copy_len = strnlen(serial, sizeof(serial) - 1);
        size_t max_copy = (size_t)(buf_len - 1);
        if (copy_len > max_copy) {
            copy_len = max_copy;
        }
        memcpy(out_buf, serial, copy_len);
        out_buf[copy_len] = '\0';
        return 0;
    }
    return -1;
}
