/* P4 上传与离线 SHA 共用的 NOR 文件源和录音清单解析。 */
#ifndef P4_LOCAL_SOURCE_H
#define P4_LOCAL_SOURCE_H

/* 只接受最多 512 字节的清单。读盘时额外读取一个字节用于判定超限。 */
#define P4_LOCAL_MANIFEST_MAX 512u

struct p4_local_source {
/* 录音由 Shell 持有并统一关闭。此处只保存句柄、下次读位置和清单声明的长度。 */
    struct fs_file_t file;
    uint32_t position, size;

/* 清单文本存放在源对象内。record 借用这些字符串，直到传输结束才释放源对象。 */
    char id[15], filename[64], recorded_at[21], md5[33], sha256[65];
};

/**
 * @brief            按字节范围读取已打开的 NOR 录音。
 * @param   context  [输入输出] 持有文件句柄和位置记录的 p4_local_source。
 * @param   offset   [输入] 从文件开头计的字节偏移。
 * @param   data     [输出] 至少能写入 size 字节的缓冲区。
 * @param   size     [输入] 要读取的字节数。
 * @retval           0 表示完整读取。-EINVAL 表示范围越界，-EIO 表示定位或读取失败。
 * @note             绑定到 p4_record.read。顺序读取复用当前位置，短读后令位置记录失效。
 */
static int p4_local_read(void *context, uint32_t offset, uint8_t *data, unsigned int size)
{
    struct p4_local_source *source = context;
    uint32_t length = source->size;

    /* 先检查起点，再按剩余长度检查请求范围，避免 offset + size 溢出。 */
    if(offset > length || size > length - offset)
    {
        return -EINVAL;
    }
    if(offset != source->position && fs_seek(&source->file, offset, FS_SEEK_SET))
    {
        return -EIO;
    }

    /* 下层短读可能已推进文件指针。废弃缓存位置，下次读时强制重新定位。 */
    if(fs_read(&source->file, data, size) != (ssize_t)size)
    {
        source->position = UINT32_MAX;
        return -EIO;
    }
    source->position = offset + size;
    return 0;
}

/**
 * @brief             取得唯一的 JSON 文本字段并解码到调用方缓冲区。
 * @param   root      [输入] 已解析的清单根对象。
 * @param   key       [输入] 字段名。
 * @param   out       [输出] 接收以空字符结尾的字段文本。
 * @param   capacity  [输入] out 总容量，单位为字节。
 * @retval            true 表示取得非空文本，false 表示字段缺失、类型不符或无法写入。
 */
static bool p4_local_text(struct p4_json root, const char *key, char *out, size_t capacity)
{
    struct p4_json value;

    return p4_json_get(root, key, &value) == 1 && p4_json_string(value, out, capacity) > 0;
}

/**
 * @brief         从清单取得一个无符号 32 位整数字段。
 * @param   root  [输入] 已解析的清单根对象。
 * @param   key   [输入] 字段名。
 * @param   out   [输出] 接收数值。
 * @retval        true 表示成功，false 表示字段缺失、类型不符或超出范围。
 */
static bool p4_local_number(struct p4_json root, const char *key, uint32_t *out)
{
    struct p4_json value;

    return p4_json_get(root, key, &value) == 1 && !p4_json_u32(value, out);
}

/**
 * @brief         逐字节核对录音时间的 UTC 文本格式。
 * @param   text  [输入] 以空字符结尾的时间文本。
 * @retval        true 表示符合 YYYY-MM-DDTHH:MM:SSZ 的外形。
 * @note          数字位只检查字符范围，日期换算由上层负责。
 */
static bool p4_local_timestamp(const char *text)
{
    static const char format[] = "0000-00-00T00:00:00Z";

    if(strlen(text) != sizeof(format) - 1u)
    {
        return false;
    }
    for(size_t i = 0; i < sizeof(format) - 1u; ++i)
    {
        if(format[i] == '0' ? (text[i] < '0' || text[i] > '9') : text[i] != format[i])
        {
            return false;
        }
    }
    return true;
}

/**
 * @brief           将清单中的录音身份、长度和摘要绑定到上传数据源。
 * @param   source  [输入输出] 持有文件状态以及清单字段的实际存储。
 * @param   record  [输出] 录音描述及读回调。
 * @param   data    [输入] 清单 JSON 的原始字节。
 * @param   length  [输入] 清单长度，单位为字节。
 * @retval          0 表示绑定完成，-EINVAL 表示字段缺失、格式不符或超过本地上限。
 * @note            阶段 1 检查字段 → 2 校验文本格式 → 3 绑定借用指针。
 */
static int p4_local_parse(struct p4_local_source *source, struct p4_record *record,
                          const char *data, size_t length)
{
    struct p4_json root;

    /* 阶段 1｜校验字段是否齐全并限制字节长度、时长和分片提示。缺项或越界时不建立上传记录。 */
    if(p4_json_document(data, length, &root) ||
       !p4_local_text(root, "localFileId", source->id, sizeof(source->id)) ||
       !p4_local_text(root, "originalFileName", source->filename, sizeof(source->filename)) ||
       !p4_local_text(root, "recordedAt", source->recorded_at, sizeof(source->recorded_at)) ||
       !p4_local_text(root, "fileMd5", source->md5, sizeof(source->md5)) ||
       !p4_local_text(root, "sha256", source->sha256, sizeof(source->sha256)) ||
       !p4_local_number(root, "fileSize", &record->size) || !record->size || record->size > SFILE_MAX_SIZE ||
       !p4_local_number(root, "durationMs", &record->duration_ms) || !record->duration_ms ||
       !p4_local_number(root, "partSize", &record->part_size) || !record->part_size || record->part_size > P4_PART_SIZE)
    {
        return -EINVAL;
    }

    /* 阶段 2｜限制录音 ID、时间、十六进制摘要以及单个 .m4a 文件名。后续用于签名和拼接本地路径。 */
    size_t n = strlen(source->filename);
    if(strspn(source->id, "0123456789") != 14u || !p4_local_timestamp(source->recorded_at) ||
       strspn(source->md5, "0123456789abcdef") != 32u || strspn(source->sha256, "0123456789abcdef") != 64u ||
       n <= 4u || source->filename[0] == '.' || strcmp(source->filename + n - 4u, ".m4a") ||
       strspn(source->filename, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-") != n)
    {
        return -EINVAL;
    }

    /* 阶段 3｜回调和文本均借用 source。调用方需保持整个对象有效，直至上传或离线验源结束。 */
    source->size = record->size;
    record->source = source;
    record->read = p4_local_read;
    record->local_id = source->id;
    record->filename = source->filename;
    record->recorded_at = source->recorded_at;
    record->sample_md5 = source->md5;
    record->sha256 = source->sha256;
    return 0;
}

/**
 * @brief           读取并关闭清单，再交给 p4_local_parse() 校验。
 * @param   source  [输入输出] 保存解析出的文本和随后打开的录音文件状态。
 * @param   record  [输出] 成功时可供 P4 使用的录音描述。
 * @param   path    [输入] 清单的文件系统绝对路径。
 * @param   buffer  [输出] 至少为 P4_LOCAL_MANIFEST_MAX + 1 字节的暂存区。
 * @retval          0 表示成功。打开、读取、关闭和解析错误向调用方传递，超过上限返回 -EFBIG。
 */
static int p4_local_manifest(struct p4_local_source *source, struct p4_record *record,
                             const char *path, char buffer[P4_LOCAL_MANIFEST_MAX + 1u])
{
    struct fs_file_t file;

    fs_file_t_init(&file);
    int ret = fs_open(&file, path, FS_O_READ);
    if(ret)
    {
        return ret;
    }

    size_t length = 0;

    /* 循环读取到文件结尾或多读到一个字节。读错也继续走 fs_close()。 */
    while(length <= P4_LOCAL_MANIFEST_MAX)
    {
        ssize_t count = fs_read(&file, buffer + length, P4_LOCAL_MANIFEST_MAX + 1u - length);
        if(count < 0)
        {
            ret = (int)count;
            break;
        }
        if(!count)
        {
            break;
        }
        length += (size_t)count;
    }
    int closed = fs_close(&file);
    if(ret || closed)
    {
        return ret ? ret : closed;
    }
    return length <= P4_LOCAL_MANIFEST_MAX ? p4_local_parse(source, record, buffer, length) : -EFBIG;
}

#endif
