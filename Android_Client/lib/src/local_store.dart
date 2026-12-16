import 'dart:convert';
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:pointycastle/export.dart';

import 'package:path_provider/path_provider.dart';

import 'logic.dart';

/// Local data storage on the phone: an offline copy of the user's own
/// conversations, so history stays readable without the host or internet.
///
/// Files live in the app-private support directory (other apps cannot read
/// it; Android backup and device transfer are disabled in the manifest).
/// One folder per account; deleted on sign-out. No passwords or tokens.
class LocalStore {
  LocalStore(this.root, [Uint8List? key]) : _key = key ?? _random(32);
  final Uint8List _key;
  static Uint8List _random(int length) {
    final random = Random.secure();
    return Uint8List.fromList(List.generate(length, (_) => random.nextInt(256)));
  }

  Uint8List _crypt(String name, bool encrypt, Uint8List nonce, Uint8List input) {
    final cipher = GCMBlockCipher(AESEngine());
    cipher.init(encrypt, AEADParameters(KeyParameter(_key), 128, nonce, utf8.encode(name)));
    return cipher.process(input);
  }

  final Directory root;
  static const maxMessages = 300;
  static const maxConversations = 200;
  static final _safeId = RegExp(r'^[0-9a-fA-F-]{36}$');

  static Future<LocalStore> forUser(String userId, {required String host}) async {
    if (!_safeId.hasMatch(userId)) throw ArgumentError('invalid user id');
    final base = await getApplicationSupportDirectory();
    const storage = FlutterSecureStorage(
      iOptions: IOSOptions(accessibility: KeychainAccessibility.unlocked_this_device, synchronizable: false),
    );
    final id = base64Url.encode(SHA256Digest().process(utf8.encode('$host/$userId')));
    final key = 'cache_$id';
    final stored = await storage.read(key: key);
    final bytes = stored == null ? _random(32) : base64Decode(stored);
    if (stored == null) await storage.write(key: key, value: base64Encode(bytes));
    return LocalStore(Directory('${base.path}/chelsy_cache/$id'), bytes);
  }

  File _file(String name) => File('${root.path}/$name');

  Future<void> _write(String name, Object value) async {
    await root.create(recursive: true);
    final tmp = _file('$name.tmp');
    final nonce = _random(12);
    final data = _crypt(name, true, nonce, utf8.encode(jsonEncode(value)));
    await tmp.writeAsBytes([...nonce, ...data], flush: true);
    await tmp.rename(_file(name).path); // atomic replace: no half-written cache
  }

  Future<dynamic> _read(String name) async {
    final f = _file(name);
    if (!await f.exists()) return null;
    try {
      final bytes = await f.readAsBytes();
      if (bytes.length < 28) return null;
      return jsonDecode(utf8.decode(_crypt(name, false, bytes.sublist(0, 12), bytes.sublist(12))));
    } on InvalidCipherTextException {
      return null;
    } on FormatException {
      return null;
    }
  }

  Future<void> saveConversations(List<Conversation> items) =>
      _write('conversations.json', items.take(maxConversations).map((c) => c.toJson()).toList());

  Future<List<Conversation>> loadConversations() async {
    final data = await _read('conversations.json');
    if (data is! List) return [];
    return data.whereType<Map<String, dynamic>>().map(Conversation.fromJson).toList();
  }

  Future<void> saveMessages(String conversationId, List<ChatMessage> messages) async {
    if (!_safeId.hasMatch(conversationId)) return;
    final tail = messages.where((m) => !m.pending).toList();
    final start = tail.length > maxMessages ? tail.length - maxMessages : 0;
    await _write('c_$conversationId.json', tail.sublist(start).map((m) => m.toJson()).toList());
  }

  Future<List<ChatMessage>> loadMessages(String conversationId) async {
    if (!_safeId.hasMatch(conversationId)) return [];
    final data = await _read('c_$conversationId.json');
    if (data is! List) return [];
    return data.whereType<Map<String, dynamic>>().map(ChatMessage.fromJson).toList();
  }

  Future<void> clear() async {
    if (await root.exists()) await root.delete(recursive: true);
  }
}
