#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "formats_generated.h"

int detect(const char *filename) {
    FILE *file = fopen(filename, "rb");
    if (!file) {
        perror(filename);
        return 1;
    }

    fseek(file, 0, SEEK_END);
    long size = ftell(file);

    if (size < 0) {
        perror("ftell");
        fclose(file);
        return 1;
    }

    for (size_t i = 0; i < FORMAT_COUNT; i++) {
        rewind(file);

        if (formats[i].detect(file, (size_t)size)) {
            printf("%s\n", formats[i].name);
        }
    }

    fclose(file);
    return 0;
}

int main(int argc, char **argv)
{
    const char *command = (argc > 1) ? argv[1] : "detect";

    if (strcmp(command, "detect") == 0) {
        if (argc < 3) {
            fprintf(stderr, "usage: %s detect <file>\n", argv[0]);
            return 1;
        }

        int validation_status = detect(argv[2]);

        if (validation_status != 0) {
            fprintf(stderr, "error while detecting the format\n");
            return 1;
        }
    }
    else if (strcmp(command, "list") == 0) {
        for (size_t i = 0; i < FORMAT_COUNT; i++)
        {
            printf("%s\n", formats[i].name);
        }
    }
    else if (strcmp(command, "example") == 0) {
        if (argc < 3) {
            fprintf(stderr, "usage: %s example <format>\n", argv[0]);
            return 1;
        }

        int found = 0;
        for (size_t i = 0; i < FORMAT_COUNT; i++) {
            if (strcmp(argv[2], formats[i].name) == 0) {
                fwrite(formats[i].example, 1, formats[i].example_len, stdout);
                found = 1;
                break;
            }
        }

        if (!found) {
            fprintf(stderr, "unknown format: %s\n", argv[2]);
            return 1;
        }
    }
    else if (strcmp(command, "type") == 0) {
        if (argc < 3) {
            fprintf(stderr, "usage: %s type <format>\n", argv[0]);
            return 1;
        }

        int found = 0;
        for (size_t i = 0; i < FORMAT_COUNT; i++) {
            if (strcmp(argv[2], formats[i].name) == 0) {
                if (formats[i].data_type == FORMAT_TEXT) {
                    printf("TEXT\n");
                }
                else if (formats[i].data_type == FORMAT_BINARY) {
                    printf("BINARY\n");
                }
                found = 1;
                break;
            }
        }

        if (!found) {
            fprintf(stderr, "unknown format: %s\n", argv[2]);
            return 1;
        }
    }

    return 0;
}