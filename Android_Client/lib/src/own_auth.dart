import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;

import 'secure_storage.dart';
import 'logic.dart';

/// Own Host Auth (0.9.4). Replaces Supabase Auth for productive login.
class OwnAuth {
  OwnAuth({http.Client? client}) : _client = client ?? http.Client();

  final http.Client _client;
  String? accessToken;
  String? refreshToken;
  String? email;
  String? userId;
  String host = '';
  DateTime? _expires;
  Future<bool>? _refresh;

  Future<http.Response> _post(String path, Map<String, dynamic> body, int timeout, {String? bearer}) async {
    final req = http.Request('POST', Uri.parse('$host/api/v3/auth/$path'))
      ..followRedirects = false
      ..headers.addAll({'Content-Type': 'application/json', 'Accept': 'application/json',
        if (bearer != null) 'Authorization': 'Bearer $bearer'})
      ..body = jsonEncode(body);
    final response = await _client.send(req).then(http.Response.fromStream).timeout(Duration(seconds: timeout));
    if (response.statusCode >= 300 && response.statusCode < 400) {
      throw AuthFailure('Перенаправление Host запрещено');
    }
    return response;
  }

  void _deadline(Map<String, dynamic> data) {
    _expires = DateTime.now().add(Duration(seconds: ((data['access_expires_in'] as int?) ?? 600) - 30));
  }

  Future<void> login(String hostUrl, String email, String password) async {
    host = validateHostUrl(hostUrl);
    final resp = await _post('login', {'email': email.trim(), 'password': password, 'device_label': Platform.operatingSystem}, 20);
    final data = jsonDecode(resp.body.isEmpty ? '{}' : resp.body) as Map<String, dynamic>;
    if (resp.statusCode >= 400) {
      throw AuthFailure((data['message'] ?? data['error'] ?? 'Ошибка входа').toString());
    }
    accessToken = data['access_token'] as String?;
    refreshToken = data['refresh_token'] as String?;
    final user = data['user'] as Map<String, dynamic>? ?? {};
    if (user['must_change'] == true) {
      await logout();
      throw AuthFailure('Сначала смените временный пароль в веб-кабинете Host.');
    }
    _deadline(data);
    this.email = (user['email'] ?? email).toString();
    userId = user['id']?.toString();
    if (accessToken == null || refreshToken == null) {
      throw AuthFailure('Нет токенов сессии');
    }
    await SecureStore.saveTokens(host: host, access: accessToken!, refresh: refreshToken!);
  }

  Future<bool> resume() => _refresh ??= _resume().whenComplete(() { _refresh = null; });

  Future<bool> _resume() async {
    final stored = await SecureStore.loadTokens();
    if (stored == null) return false;
    host = validateHostUrl(stored.host);
    refreshToken = stored.refresh;
    accessToken = stored.access.isEmpty ? null : stored.access;
    try {
      final resp = await _post('refresh', {'refresh_token': refreshToken}, 12);
      final data = jsonDecode(resp.body.isEmpty ? '{}' : resp.body) as Map<String, dynamic>;
      if (resp.statusCode == 401) {
        // Only clear on definitive auth rejection (SEC-02 revoke / invalid refresh).
        await SecureStore.clearTokens();
        accessToken = null;
        refreshToken = null;
        return false;
      }
      if (resp.statusCode >= 400) {
        // Transient server error: keep persisted refresh for the next attempt.
        return accessToken != null && accessToken!.isNotEmpty;
      }
      accessToken = data['access_token'] as String?;
      refreshToken = data['refresh_token'] as String? ?? refreshToken;
      final user = data['user'] as Map<String, dynamic>? ?? {};
      _deadline(data);
      email = user['email']?.toString() ?? email;
      userId = user['id']?.toString() ?? userId;
      if (accessToken == null) return false;
      await SecureStore.saveTokens(host: host, access: accessToken!, refresh: refreshToken!);
      return true;
    } on SocketException {
      return accessToken != null && accessToken!.isNotEmpty;
    } on TimeoutException {
      return accessToken != null && accessToken!.isNotEmpty;
    } on http.ClientException {
      return accessToken != null && accessToken!.isNotEmpty;
    } catch (_) {
      return accessToken != null && accessToken!.isNotEmpty;
    }
  }

  Future<String> token() async {
    if (accessToken == null || _expires == null || DateTime.now().isAfter(_expires!)) {
      final ok = await resume();
      if (!ok || accessToken == null) {
        throw AuthFailure('Нужно войти');
      }
    }
    return accessToken!;
  }

  Future<void> logout() async {
    try {
      if (accessToken != null && host.isNotEmpty) {
        await _post('logout', {}, 8, bearer: accessToken);
      }
    } catch (_) {}
    accessToken = null;
    refreshToken = null;
    await SecureStore.clearTokens();
  }
}

class AuthFailure implements Exception {
  AuthFailure(this.message);
  final String message;
  @override
  String toString() => message;
}
