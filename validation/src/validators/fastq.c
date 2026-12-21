#include "fastq.h"

int _is_valid_fastq_sequence_char(char c)
{
    return (c >= 'A' && c <= 'Z') ||
           (c >= 'a' && c <= 'z') ||
           c == '*' || c == '.' || c == '-';
}

int _is_valid_fastq_quality_char(char c)
{
    return (c >= 0x21 && c <= 0x7e);
}

int validate_fastq(FILE *file, size_t size)
{
    if (!file || size == 0) return 0;

    size_t index = 0;
    int c;

    int num_lines = 1;
    while (index < size)
    {
        c = fgetc(file);
        index++;

        if (c == '\n' && index < size)
            num_lines++;
    }

    // each sequence must be exactly 4 lines
    if (num_lines % 4 != 0) return 0;

    // return to the beginning
    if (fseek(file, -(long)size, SEEK_CUR) != 0) return 0;

    index = 0;
    while (index < size)
    {
        // Validate header
        if (fgetc(file) != '@') return 0;
        index++;
        
        size_t header_length = 0;
        while (index < size)
        {
            c = fgetc(file);
            index++;

            if (c == '\n') break;
            header_length++;
        }
        if (header_length == 0 || c != '\n') return 0;

        // validate sequence
        size_t sequence_length = 0;
        while (index < size)
        {
            c = fgetc(file);
            index++;

            if (c == '\n') break;
            if (!_is_valid_fastq_sequence_char(c)) return 0;
            sequence_length++;
        }
        if (sequence_length == 0 || c != '\n') return 0;

        // validate separator line
        if (index >= size || fgetc(file) != '+') return 0;
        index++;

        while (index < size)
        {
            c = fgetc(file);
            index++;

            if (c == '\n') break;
        }
        if (c != '\n') return 0;

        // validate quality
        size_t quality_length = 0;
        while (index < size)
        {
            c = fgetc(file);
            index++;

            if (c == '\n') break;
            if (!_is_valid_fastq_quality_char(c)) return 0;
            quality_length++;
        }
        // Quality length must match sequence length
        if (quality_length == 0 || quality_length != sequence_length)
            return 0;
    }

    return 1;
}