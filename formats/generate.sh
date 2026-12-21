FORMAT_DIR="src/formats"
EXAMPLES_DIR="examples"
LIST="formats.csv"
OUTPUT="src/formats_generated.h"
EXAMPLES_OUTPUT="src/formats_examples_generated.h"

cat > "$OUTPUT" << 'EOF'
#ifndef FORMATS_GENERATED_H
#define FORMATS_GENERATED_H

#include <stdio.h>
#include <stddef.h>

#include "formats_examples_generated.h"

EOF

# Generate includes
while IFS=';' read -r name _ || [[ -n "$name" ]]; do
    [[ -z "$name" || "$name" == \#* ]] && continue
    echo "#include \"formats/$name.h\"" >> "$OUTPUT"
done < "$LIST"

echo "" >> "$OUTPUT"

# Embed examples
cat > "$EXAMPLES_OUTPUT" << 'EOF'
#ifndef FORMATS_EXAMPLES_GENERATED_H
#define FORMATS_EXAMPLES_GENERATED_H

EOF

while IFS=';' read -r name _ _ example || [[ -n "$name" ]]; do
    [[ -z "$name" || "$name" == \#* ]] && continue
    xxd -i -n "${name}_example" "$EXAMPLES_DIR/${name}/$example" >> "$EXAMPLES_OUTPUT"
    echo "" >> "$EXAMPLES_OUTPUT"
done < "$LIST"

echo "#endif" >> "$EXAMPLES_OUTPUT"

# Struct definitions
cat >> "$OUTPUT" << 'EOF'
enum FormatType {
    FORMAT_TEXT,
    FORMAT_BINARY
};

struct Format {
    const char *name;
    int (*detect)(FILE *, size_t);
    enum FormatType data_type;
    const unsigned char *example;
    size_t example_len;
};

static struct Format formats[] = {
EOF

# Generate format entries
while IFS=';' read -r name display_name type example || [[ -n "$name" ]]; do
    [[ -z "$name" || "$name" == \#* ]] && continue

    case "$type" in
        TEXT)   ctype="FORMAT_TEXT" ;;
        BINARY) ctype="FORMAT_BINARY" ;;
        *)
            echo "Unknown format type: $type" >&2
            exit 1
            ;;
    esac

    echo "    {\"$display_name\", detect_$name, $ctype, ${name}_example, sizeof(${name}_example)}," >> "$OUTPUT"
done < "$LIST"

cat >> "$OUTPUT" << 'EOF'
};

#define FORMAT_COUNT (sizeof(formats) / sizeof(formats[0]))

#endif
EOF