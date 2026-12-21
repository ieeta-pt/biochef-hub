#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "validators_generated.h"

int validate(const char *filename) {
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

    for (size_t i = 0; i < VALIDATOR_COUNT; i++) {
        rewind(file);

        if (validators[i].validate(file, (size_t)size)) {
            printf("%s\n", validators[i].name);
        }
    }

    fclose(file);
    return 0;
}

int main(int argc, char **argv)
{
    const char *command = (argc > 1) ? argv[1] : "validate";

    if (strcmp(command, "validate") == 0) {
        if (argc < 3) {
            fprintf(stderr, "usage: %s validate <file>\n", argv[0]);
            return 1;
        }

        int validation_status = validate(argv[2]);

        if (validation_status != 0) {
            fprintf(stderr, "error while validating\n");
            return 1;
        }
    }
    else if (strcmp(command, "list") == 0) {
        for (size_t i = 0; i < VALIDATOR_COUNT; i++)
        {
            printf("%s\n", validators[i].name);
        }
    }
    else if (strcmp(command, "example") == 0) {
        if (argc < 3) {
            fprintf(stderr, "usage: %s example <format>\n", argv[0]);
            return 1;
        }

        int found = 0;
        for (size_t i = 0; i < VALIDATOR_COUNT; i++) {
            if (strcmp(argv[2], validators[i].name) == 0) {
                fwrite(validators[i].examples[0].data, 1, validators[i].examples[0].size, stdout);
                found = 1;
                break;
            }
        }

        if (!found) {
            fprintf(stderr, "unknown validator: %s\n", argv[2]);
            return 1;
        }
    }
    else if (strcmp(command, "type") == 0) {
        if (argc < 3) {
            fprintf(stderr, "usage: %s type <format>\n", argv[0]);
            return 1;
        }

        int found = 0;
        for (size_t i = 0; i < VALIDATOR_COUNT; i++) {
            if (strcmp(argv[2], validators[i].name) == 0) {
                if (validators[i].data_type == VALIDATOR_TEXT) {
                    printf("TEXT\n");
                }
                else if (validators[i].data_type == VALIDATOR_BINARY) {
                    printf("BINARY\n");
                }
                found = 1;
                break;
            }
        }

        if (!found) {
            fprintf(stderr, "unknown validator: %s\n", argv[2]);
            return 1;
        }
    }

    return 0;
}