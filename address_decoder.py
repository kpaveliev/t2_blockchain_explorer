import hashlib
import base58

# --- КОНСТАНТЫ ---
# Префиксы версий для Base58Check (Mainnet)
VERSION_P2PKH = b'\x00' # Адреса на '1'
VERSION_P2SH = b'\x05'  # Адреса на '3'

# Алфавит Bech32 (без 1, b, i, o)
BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


# --- 1. КРИПТОГРАФИЧЕСКИЕ / ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ---

def double_sha256(data: bytes) -> bytes:
    """Вычисляет двойной SHA-256 хеш (SHA256(SHA256(data)))."""
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()

def calculate_base58_checksum(payload: bytes) -> bytes:
    """Вычисляет 4-байтовую контрольную сумму для Base58Check."""
    # Берем первые 4 байта двойного хеша
    return double_sha256(payload)[:4]

def base58check_encode(version_prefix: bytes, hash_data: bytes) -> str:
    """Кодирует хеш в Base58Check."""
    # 1. Добавление Префикса Версии (Version Byte)
    full_payload = version_prefix + hash_data
    
    # 2. Вычисление Контрольной Суммы
    checksum = calculate_base58_checksum(full_payload)
    
    # 3. Конкатенация
    data_to_encode = full_payload + checksum
    
    # 4. Кодирование Base58
    # base58.b58encode автоматически обрабатывает ведущие нули (добавляя '1')
    encoded_string = base58.b58encode(data_to_encode).decode('utf-8')
    
    # Обработка ведущих нулей (Base58 пропускает их, Base58Check добавляет '1' за каждый 0x00)
    leading_zeros = len(full_payload) - len(full_payload.lstrip(b'\x00'))
    
    # Добавление символа '1' за каждый ведущий 0x00 байт
    return '1' * leading_zeros + encoded_string

def hash160(data: bytes) -> bytes:
    """Вычисляет RIPEMD-160(SHA-256(data))."""
    sha256_hash = hashlib.sha256(data).digest()
    ripemd160_hash = hashlib.new('ripemd160', sha256_hash).digest()
    return ripemd160_hash


# --- ФУНКЦИИ BECH32 ---

def polymod(values: list) -> int:
    """Вычисляет полином для контрольной суммы Bech32."""
    generator = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233fa, 0x2a1462b3]
    chk = 1
    for value in values:
        top = chk >> 25
        chk = (chk & 0x1ffffff) << 5 ^ value
        for i in range(5):
            if (top >> i) & 1:
                chk ^= generator[i]
    return chk

def convert_bits(data: bytes, from_bits: int, to_bits: int, pad: bool = True) -> list:
    """Преобразует биты из одной разрядности в другую (например, 8-bit в 5-bit)."""
    acc = 0
    count = 0
    output = []
    
    for value in data:
        acc = (acc << from_bits) | value
        count += from_bits
        while count >= to_bits:
            count -= to_bits
            # Извлекаем старшие 'to_bits' биты
            output.append((acc >> count) & ((1 << to_bits) - 1))
            
    if pad and count > 0:
        # Заполнение нулями (для Base32)
        output.append((acc << (to_bits - count)) & ((1 << to_bits) - 1))
        
    return output

def bech32_encode(hrp: str, data: list) -> str:
    """Кодирует байты данных в строку Bech32 (Native SegWit)."""
    # 1. Формируем список для полинома (HRP + разделитель + данные)
    combined = [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp] + data
    
    # 2. Вычисляем контрольную сумму (6 символов)
    checksum = polymod(combined + [0, 0, 0, 0, 0, 0]) ^ 1
    
    # 3. Преобразуем контрольную сумму в 5-битные символы
    checksum_list = [(checksum >> (5 * (5 - i))) & 31 for i in range(6)]
    
    # 4. Формируем финальную строку
    encoded_data = [BECH32_CHARSET[d] for d in data + checksum_list]
    
    return hrp + '1' + "".join(encoded_data)


# --- ОСНОВНАЯ ФУНКЦИЯ ДЕКОДИРОВАНИЯ ---

def decode_script_to_address(script_hex: str) -> str | None:
    """
    Анализирует scriptPubKey (hex) по шаблонам и декодирует в соответствующий адрес.
    Поддерживает P2PKH, P2SH, P2WPKH, P2PK.
    """
    try:
        # Длина скрипта в символах HEX
        script_len = len(script_hex)
        
        # Конвертация HEX в байты
        script_bytes = bytes.fromhex(script_hex)
        
        # --- 1. P2WPKH (Native SegWit, bc1q...) ---
        # Шаблон: OP_0 [20-байтовый-хеш] (0014...)
        if script_len == 44 and script_hex.startswith('0014'): # 22 байта
            # Извлекаем 20-байтовый Witness Program (хеш)
            witness_program = script_bytes[2:] # Пропускаем 00 и 14
            
            # Преобразуем 8-битные байты в 5-битные группы для Bech32
            data_5bit = convert_bits(witness_program, 8, 5)
            
            # Кодируем в Bech32
            # Версия 0, поэтому префикс bc (Mainnet)
            return bech32_encode('bc', [0] + data_5bit)
            
        # --- 2. P2SH (Адреса на '3') ---
        # Шаблон: OP_HASH160 [20-байтовый-хеш] OP_EQUAL (a914...87)
        if script_len == 46 and script_hex.startswith('a914') and script_hex.endswith('87'): # 23 байта
            # Извлекаем 20-байтовый хеш
            script_hash = script_bytes[2:-1] # Пропускаем a914 и 87
            
            # Кодируем в Base58Check с префиксом P2SH
            return base58check_encode(VERSION_P2SH, script_hash)
            
        # --- 3. P2PKH (Legacy, Адреса на '1') ---
        # Шаблон: OP_DUP OP_HASH160 [20-байтовый-хеш] OP_EQUALVERIFY OP_CHECKSIG (76a914...88ac)
        if script_len == 50 and script_hex.startswith('76a914') and script_hex.endswith('88ac'): # 25 байт
            # Извлекаем 20-байтовый хеш публичного ключа
            pubkey_hash = script_bytes[3:-2] # Пропускаем 76a914 и 88ac
            
            # Кодируем в Base58Check с префиксом P2PKH
            return base58check_encode(VERSION_P2PKH, pubkey_hash)

        # --- 4. P2PK (Pay to Public Key) - для старых транзакций ---
        # Шаблон: [публичный ключ] OP_CHECKSIG
        # Пример: 41[65-байтный публичный ключ]ac
        if script_len == 134 and script_hex.endswith('ac'): # 67 байт
            # Извлекаем публичный ключ (первые 65 байт после длины)
            pubkey = script_bytes[1:-1] # Пропускаем первый байт (длину) и последний (ac)
            
            # Вычисляем hash160 от публичного ключа
            pubkey_hash = hash160(pubkey)
            
            # Кодируем в Base58Check с префиксом P2PKH
            return base58check_encode(VERSION_P2PKH, pubkey_hash)

        # --- 5. P2PK (сжатый публичный ключ) ---
        # Шаблон: 21[33-байтный сжатый публичный ключ]ac
        if script_len == 70 and script_hex.endswith('ac'): # 35 байт
            # Извлекаем сжатый публичный ключ
            pubkey = script_bytes[1:-1] # Пропускаем первый байт (длину) и последний (ac)
            
            # Вычисляем hash160 от публичного ключа
            pubkey_hash = hash160(pubkey)
            
            # Кодируем в Base58Check с префиксом P2PKH
            return base58check_encode(VERSION_P2PKH, pubkey_hash)

        # Если ни один шаблон не совпал
        return None
        
    except Exception as e:
        # Логирование ошибок декодирования
        print(f"Ошибка при декодировании скрипта {script_hex[:20]}...: {e}")
        return None

# ВНИМАНИЕ: Для работы Bech32 требуется 'base58' (pip install base58)