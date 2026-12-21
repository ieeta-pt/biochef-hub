VALIDATOR_DIR="src/validators"
EXAMPLES_DIR="examples"
LIST="validators.list"
OUTPUT="src/validators_generated.h"
EXAMPLES_OUTPUT="src/validators_examples_generated.h"

cat > "$OUTPUT" << 'EOF'
#ifndef VALIDATORS_GENERATED_H
#define VALIDATORS_GENERATED_H

#include <stddef.h>

#include "validators_examples_generated.h"

EOF

# Generate includes
while IFS=';' read -r name _ || [[ -n "$name" ]]; do
    [[ -z "$name" || "$name" == \#* ]] && continue
    echo "#include \"validators/$name.h\"" >> "$OUTPUT"
done < "$LIST"

echo "" >> "$OUTPUT"

# Embed examples
cat > "$EXAMPLES_OUTPUT" << 'EOF'
#ifndef VALIDATORS_EXAMPLES_GENERATED_H
#define VALIDATORS_EXAMPLES_GENERATED_H

EOF

while IFS=';' read -r name _ _ || [[ -n "$name" ]]; do
    [[ -z "$name" || "$name" == \#* ]] && continue

    for example in "$EXAMPLES_DIR/$name"/*; do
        [[ -f "$example" ]] || continue

        filename=$(basename "$example")
        filename="${filename%.*}"

        xxd -i -n "${name}_example_${filename}" "$example" >> "$EXAMPLES_OUTPUT"
        echo "" >> "$EXAMPLES_OUTPUT"
    done
done < "$LIST"

echo "#endif" >> "$EXAMPLES_OUTPUT"

# Struct definitions
cat >> "$OUTPUT" << 'EOF'
enum ValidatorType {
    VALIDATOR_TEXT,
    VALIDATOR_BINARY
};

struct ValidatorExample {
    const char *name;
    const unsigned char *data;
    size_t size;
};

struct Validator {
    const char *name;
    int (*validate)(FILE*, size_t);
    enum ValidatorType data_type;
    const struct ValidatorExample *examples;
    size_t example_count;
};

EOF

# Generate example lists
while IFS=';' read -r name _ _ || [[ -n "$name" ]]; do
    [[ -z "$name" || "$name" == \#* ]] && continue

    echo "static const struct ValidatorExample ${name}_examples[] = {" >> "$OUTPUT"

    for example in "$EXAMPLES_DIR/$name"/*; do
        [[ -f "$example" ]] || continue

        filename=$(basename "$example")
        filename="${filename%.*}"

        echo "    {\"$filename\", ${name}_example_${filename}, sizeof(${name}_example_${filename})}," >> "$OUTPUT"
    done

    echo "};" >> "$OUTPUT"
    echo "" >> "$OUTPUT"
done < "$LIST"

# Generate validator entries
cat >> "$OUTPUT" << 'EOF'
static struct Validator validators[] = {
EOF

while IFS=';' read -r name display_name type || [[ -n "$name" ]]; do
    [[ -z "$name" || "$name" == \#* ]] && continue

    case "$type" in
        TEXT)   ctype="VALIDATOR_TEXT" ;;
        BINARY) ctype="VALIDATOR_BINARY" ;;
        *)
            echo "Unknown validator type: $type" >&2
            exit 1
            ;;
    esac

    echo "    {\"$display_name\", validate_$name, $ctype, ${name}_examples, sizeof(${name}_examples) / sizeof(${name}_examples[0])}," >> "$OUTPUT"
done < "$LIST"

cat >> "$OUTPUT" << 'EOF'
};

#define VALIDATOR_COUNT (sizeof(validators) / sizeof(validators[0]))

#endif
EOF
