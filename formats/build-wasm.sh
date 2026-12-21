bash generate.sh && emcc \
    -Wall -Wextra \
    -I src/formats \
    -o bioformats.js \
    src/main.c src/formats/*.c \
    -s MODULARIZE=1 \
    -s EXPORT_NAME="createValidator" \
    -s ENVIRONMENT=web \
    -s ALLOW_MEMORY_GROWTH=1 \
    -s INVOKE_RUN=0 \
    -s EXPORTED_FUNCTIONS='["_detect_data","_malloc","_free"]' \
    -s EXPORTED_RUNTIME_METHODS='["UTF8ToString","HEAPU8"]'