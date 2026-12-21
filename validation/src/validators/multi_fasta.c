#include "multi_fasta.h"

#include "fasta.h"

int validate_multi_fasta(FILE *file, size_t size)
{
    if (!file || size == 0) return 0;

    size_t start = 0;

    while (start < size)
    {
        if (fgetc(file) != '>') return 0;

        size_t end = start + 1;

        while (end < size && (fgetc(file)) != '>')
            end++;

        if (fseek(file, (long)start, SEEK_SET) != 0) return 0;
        
        if (!validate_fasta(file, end - start)) return 0;

        start = end;
        if (fseek(file, (long)start, SEEK_SET) != 0) return 0;
    }

    return 1;
}