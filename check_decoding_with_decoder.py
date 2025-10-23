import sys
import os
import logging
import json
import functools
import time 
import decimal 
from dotenv import load_dotenv

# Внешние библиотеки
from bitcoinrpc.authproxy import AuthServiceProxy, JSONRPCException

# --- КОНФИГУРАЦИЯ И ЗАВИСИМОСТИ ---

# Настройка логирования: Устанавливаем уровень DEBUG для подробного вывода всех этапов.
logging.basicConfig(level=logging.DEBUG, format='%(asctime)s - %(levelname)s - %(message)s') 

# Убедитесь, что файл address_decoder.py находится в той же директории
try:
    # Импортируем функцию декодирования (decode_script_to_address)
    from address_decoder import decode_script_to_address
except ImportError:
    print("❌ Ошибка: Не найден файл 'address_decoder.py'. Убедитесь, что он сохранен в папке проекта.")
    sys.exit(1)

# Загружаем переменные окружения
load_dotenv() 

# Конфигурация RPC
BITCOIN_RPC_USER = os.getenv('BITCOIN_RPC_USER', 'user')
BITCOIN_RPC_PASSWORD = os.getenv('BITCOIN_RPC_PASSWORD', 'password')
BITCOIN_RPC_HOST = os.getenv('BITCOIN_RPC_HOST', '127.0.0.1')
try:
    BITCOIN_RPC_PORT = int(os.getenv('BITCOIN_RPC_PORT', 8332)) 
except ValueError:
    logging.error("Ошибка: BITCOIN_RPC_PORT должен быть целым числом.")
    sys.exit(1)

# --- Настройка RPC-соединения ---
@functools.lru_cache(maxsize=1)
def connect_to_rpc():
    """Устанавливает и возвращает RPC-соединение."""
    url = f"http://{BITCOIN_RPC_USER}:{BITCOIN_RPC_PASSWORD}@{BITCOIN_RPC_HOST}:{BITCOIN_RPC_PORT}"
    logging.info(f"Подключение к RPC узлу: {BITCOIN_RPC_HOST}:{BITCOIN_RPC_PORT}")
    try:
        rpc_connection = AuthServiceProxy(url, timeout=60)
        # Проверка соединения
        rpc_connection.getblockcount()
        print("✅ RPC-соединение установлено успешно.")
        return rpc_connection
    except Exception as e:
        logging.error(f"Не удалось подключиться к RPC: {e}")
        sys.exit(1)

# --- Вспомогательные функции ---

def get_txid_from_block(rpc, height):
    """
    Получает txid из первого не-Coinbase транзакции в блоке.
    """
    try:
        logging.debug(f"Запрос хэша блока #{height}...")
        block_hash = rpc.getblockhash(height)
        # verbosity=2 для получения полного JSON с транзакциями
        logging.debug(f"Запрос блока {block_hash[:10]}... с транзакциями (verbosity=2)...")
        block = rpc.getblock(block_hash, 2) 
        
        # Первая транзакция всегда Coinbase. Ищем первую не-Coinbase.
        if len(block['tx']) > 1:
            txid = block['tx'][1]['txid']
            logging.debug(f"Найдена TXID в Блоке #{height}: {txid}")
            return txid
        elif len(block['tx']) == 1:
             logging.warning(f"Блок #{height} содержит только Coinbase транзакцию. Пропуск.")
             return None
        else:
            return None
    except JSONRPCException as e:
        logging.error(f"RPC ошибка при получении блока #{height}: {e}")
        return None
    except Exception as e:
        logging.error(f"Непредвиденная ошибка при поиске TXID в блоке #{height}: {e}")
        return None

# --- Основная функция декодирования с улучшенной обработкой ошибок ---

def check_transaction_decoding(rpc, txid: str, description: str, block_height: int):
    """
    Проверяет извлечение адресов из транзакции.
    Использует RPC с verbosity=2, а при неудаче - verbosity=1 и рукописный декодер.
    """
    print("\n" + "=" * 80)
    print(f"[{description}] | TXID: {txid} | Блок: #{block_height}")
    print("=" * 80)
    
    try:
        # 1. Первая попытка: RPC с verbosity=2 (возвращает декодированный JSON)
        logging.info(f"ШАГ 1 (RPC verbosity=2): Запрос транзакции {txid}...")
        tx_full_json = rpc.getrawtransaction(txid, 2)
        
        # 2. Обработка Выходов (vout)
        found_addresses_count = 0
        total_vouts = len(tx_full_json.get('vout', []))
        
        # Проверяем, является ли транзакция Coinbase
        if 'coinbase' in tx_full_json.get('vin', [{}])[0]:
            print("   -> (COINBASE) Первая транзакция блока. Нет отправителя для анализа.")
            return
            
        # Анализируем входы (vin) для получения адреса отправителя
        if tx_full_json.get('vin'):
            vin_entry = tx_full_json['vin'][0]
            if 'txid' in vin_entry:
                prev_txid = vin_entry['txid']
                vout_index = vin_entry['vout']
                
                print(f"Анализ Входа (vin[0]): Prev TXID {prev_txid[:18]}... VOUT {vout_index}")
                
                try:
                    # Получаем транзакцию, откуда берутся деньги (UTXO)
                    utxo_transaction = rpc.getrawtransaction(prev_txid, 1)
                    
                    # Извлекаем данные ВЫХОДА (vout) ИЗ ПРЕДЫДУЩЕЙ транзакции
                    utxo_output = utxo_transaction['vout'][vout_index]
                    script_pub_key = utxo_output.get('scriptPubKey', {})
                    
                    # --- ВЫВОД ПОЛНОГО RPC ОТВЕТА (как в старой версии) ---
                    print("\n================================================================================")
                    print(f"--- ПОЛНЫЙ RPC ОТВЕТ ДЛЯ ПРЕДЫДУЩЕЙ ТРАНЗАКЦИИ (UTXO) ---")
                    print(f"--- TXID: {prev_txid} ---")  
                    print("================================================================================")
                    # Печатаем полный JSON ответ UTXO
                    print(json.dumps(utxo_transaction, indent=4, default=str)) 
                    print("================================================================================")
                    
                    # --- АНАЛИЗ ---
                    
                    # Проверка на наличие 'address' (singular) или 'addresses' (plural)
                    has_address_plural = 'addresses' in script_pub_key and isinstance(script_pub_key['addresses'], list) and len(script_pub_key['addresses']) > 0
                    has_address_singular = 'address' in script_pub_key and isinstance(script_pub_key['address'], str)
                    
                    print("--------------------------------------------------------------------------------")
                    if has_address_plural or has_address_singular:
                        # Извлекаем адрес
                        sender_address = script_pub_key.get('address')
                        if not sender_address and has_address_plural:
                            sender_address = script_pub_key['addresses'][0]
                            
                        print(f"✅ АНАЛИЗ: Поле 'address' или 'addresses' НАЙДЕНО в RPC-ответе.")
                        print(f"   Адрес (из RPC): {sender_address}")
                        found_addresses_count += 1
                    else:
                        script_type = script_pub_key.get('type', 'Unknown')
                        print(f"❌ АНАЛИЗ: Поле 'address' или 'addresses' ОТСУТСТВУЕТ в RPC-ответе.")
                        print(f"   Тип скрипта: {script_type}. Для декодирования этого типа нужен внешний декодер.")
                        
                        # Попытка декодирования с помощью нашего декодера
                        script_hex = script_pub_key.get('hex')
                        if script_hex:
                            try:
                                custom_address = decode_script_to_address(script_hex)
                                if custom_address:
                                    print(f"💡 РУКОПИСНЫЙ ДЕКОДЕР УСПЕХ: Адрес: {custom_address}")
                                    found_addresses_count += 1
                                else:
                                    print(f"❌ РУКОПИСНЫЙ ДЕКОДЕР ПРОВАЛ: Не удалось декодировать скрипт.")
                            except Exception as e:
                                print(f"❌ РУКОПИСНЫЙ ДЕКОДЕР ОШИБКА: Исключение: {e}")
                        
                except JSONRPCException as e:
                    print(f"❌ Ошибка RPC при запросе UTXO {prev_txid}:{vout_index}: {e}")
                except Exception as e:
                    print(f"❌ Непредвиденная ошибка при обработке VIN: {e}")
        
        # 3. Дополнительно: анализ выходов текущей транзакции (как в новой версии)
        print(f"\n--- АНАЛИЗ ВЫХОДОВ ТЕКУЩЕЙ ТРАНЗАКЦИИ ({total_vouts} vout) ---")
        
        for i, vout in enumerate(tx_full_json.get('vout', [])):
            
            script_hex = vout['scriptPubKey']['hex']
            rpc_addresses = vout['scriptPubKey'].get('addresses')
            
            # Предполагаем, что RPC-адрес — это первый в списке, если список не пуст
            rpc_address = rpc_addresses[0] if rpc_addresses and len(rpc_addresses) > 0 else None
            
            # Если RPC не вернул адрес, проверяем поле 'address'
            if not rpc_address:
                rpc_address = vout['scriptPubKey'].get('address')
            
            # --- Попытка 1: RPC-декодирование ---
            if rpc_address:
                logging.debug(f"    VOUT #{i}: ✅ RPC УСПЕХ. Адрес: {rpc_address} (Тип: {vout['scriptPubKey'].get('type')})")
                found_addresses_count += 1
            else:
                logging.warning(f"    VOUT #{i}: ⚠️ RPC НЕ вернул адрес. Тип скрипта: {vout['scriptPubKey'].get('type')}. Запуск рукописного декодера.")
                
                # --- Попытка 2: Рукописный декодер ---
                custom_address = None

                # Пропускаем OP_RETURN и неизвестные типы
                script_type = vout['scriptPubKey'].get('type', 'unknown')
                if script_type in ['nulldata', 'unknown']:
                     print(f"    VOUT #{i}: ❕ ПРОПУСК. Тип скрипта '{script_type}'. Декодирование адреса невозможно.")
                     continue
                
                try:
                    # Применяем наш собственный декодер к raw-скрипту
                    custom_address = decode_script_to_address(script_hex)
                    
                    if custom_address:
                        # Успешное декодирование нашим декодером
                        print(f"    VOUT #{i}: 💡 РУКОПИСНЫЙ УСПЕХ: Адрес: {custom_address}")
                        found_addresses_count += 1
                    else:
                        # Рукописный декодер не смог распознать тип
                        print(f"    VOUT #{i}: ❌ РУКОПИСНЫЙ ПРОВАЛ: Декодер не смог распознать скрипт. VOUT пропускается.")
                        
                except Exception as e:
                    # Исключение в рукописном декодере
                    print(f"    VOUT #{i}: ❌ РУКОПИСНЫЙ ПРОВАЛ: Исключение в декодере: {e}. VOUT пропускается.")
                    logging.error(f"Исключение декодера для {txid[:10]}... VOUT #{i}: {e}")
                    
        
        # 4. Общий результат
        if found_addresses_count > 0:
            print(f"✅ УСПЕХ ТРАНЗАКЦИИ: Найдено {found_addresses_count} адрес(ов).")
        else:
            print(f"❌ ПРОВАЛ ТРАНЗАКЦИИ: Не удалось найти ни одного адреса после обеих попыток декодирования. Транзакция {txid[:10]}... пропускается.")
            
    except JSONRPCException as e:
        print(f"❌ ОШИБКА RPC: При запросе TXID {txid[:10]}...: {e}")
        logging.error(f"Критическая RPC ошибка при запросе {txid[:10]}...: {e}")
        
        # Вторая попытка: verbosity=1
        try:
            print(f"🔄 ВТОРАЯ ПОПЫТКА: Запрос транзакции {txid} с verbosity=1...")
            tx_verbosity1 = rpc.getrawtransaction(txid, 1)
            
            # Анализ с помощью нашего декодера
            print("💡 Применение рукописного декодера ко всей транзакции...")
            # Здесь можно добавить логику обработки с verbosity=1
            
        except Exception as e2:
            print(f"❌ ВТОРАЯ ПОПЫТКА ПРОВАЛ: {e2}")
            
    except Exception as e:
        print(f"❌ НЕПРЕДВИДЕННАЯ ОШИБКА: {e}")
        logging.error(f"Непредвиденная ошибка при обработке {txid[:10]}...: {e}")

# --- Основная логика ---
# Снижаем уровень логирования для главного блока, чтобы не загромождать вывод
logging.getLogger().setLevel(logging.INFO) 

if __name__ == '__main__':
    rpc = connect_to_rpc()
    
    TXID_OLD = None
    TXID_NEW = None
    
    try:
        current_height = rpc.getblockcount()
        logging.info(f"Текущая высота блокчейна: {current_height}")
        
        # 1. Старая транзакция (Legacy/P2PKH - RPC должен сработать)
        OLD_HEIGHT = 75000 
        if current_height >= OLD_HEIGHT:
            TXID_OLD = get_txid_from_block(rpc, OLD_HEIGHT)
            
        # 2. Новая транзакция (Современная - RPC может не сработать, нужен декодер)
        NEW_HEIGHT = current_height - 1 
        if NEW_HEIGHT < 1: NEW_HEIGHT = 1
        TXID_NEW = get_txid_from_block(rpc, NEW_HEIGHT)
             
    except Exception as e:
         print(f"❌ Не удалось автоматически найти TXID: {e}. Проверьте синхронизацию узла.")
         sys.exit(1)


    print("\n\n################################################################################")
    print("### СТАРТ ТЕСТИРОВАНИЯ ДЕКОДИРОВАНИЯ АДРЕСОВ (RPC + РУКОПИСНЫЙ ДЕКОДЕР) ###")
    print("################################################################################")
    
    # ТЕСТ 1: Старая транзакция (Проверяем RPC)
    if TXID_OLD:
         check_transaction_decoding(rpc, TXID_OLD, f"ТЕСТ 1: СТАРАЯ TX (Блок #{OLD_HEIGHT}) - Проверка надежности RPC", OLD_HEIGHT) 
    else:
         print(f"\nПропущено: Не удалось найти TXID для теста в блоке #{OLD_HEIGHT}.")
         
    # ТЕСТ 2: Новая транзакция (Проверяем ФАЛЛБЭК на рукописный декодер)
    if TXID_NEW:
         check_transaction_decoding(rpc, TXID_NEW, f"ТЕСТ 2: НОВАЯ TX (Блок #{NEW_HEIGHT}) - Проверка ФАЛЛБЭК-логики", NEW_HEIGHT) 
    else:
         print(f"\nПропущено: Не удалось найти TXID для теста в блоке #{NEW_HEIGHT}.")
         
    logging.info("\n--------------------------------------------------------------------------------")
    logging.info("--- РЕЗЮМЕ ТЕСТА ---")
    logging.info("Скрипт проверил извлечение адресов: сначала через RPC (verbosity=2), затем через рукописный декодер.")
    logging.info("Если адрес не найден после обеих попыток, VOUT считается неиндексируемым (пропущенным).")
    logging.info("Подробные шаги RPC и декодера можно увидеть в логах уровня DEBUG.")
    logging.info("--------------------------------------------------------------------------------")