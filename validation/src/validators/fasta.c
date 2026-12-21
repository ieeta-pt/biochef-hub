#include "fasta.h"

int _is_valid_fasta_sequence_char(char c)
{
    return (c >= 'A' && c <= 'Z') ||
           (c >= 'a' && c <= 'z') ||
           c == '*' || c == '.' || c == '-';
}

int validate_fasta(FILE *file, size_t size)
{
    if (!file || size == 0) return 0;

    size_t index = 0;

    if (fgetc(file) != '>') return 0;
    index++;

    size_t header_length = 0;
    while (index++ < size) 
    {
        if (fgetc(file) == '\n') break;
        header_length++;
    }
    if (header_length == 0) return 0;

    while (index++ < size)
    {
        int c = fgetc(file);

        if (c == '\n') continue;
        if (c == '>') return 0;
        if (!_is_valid_fasta_sequence_char(c)) return 0;
    }

    return 1;
}