package app.stasya.unitok;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.net.Uri;
import android.provider.Settings;
import android.widget.Toast;
import java.io.*;
import java.net.URL;
import java.security.MessageDigest;
import java.security.PublicKey;
import java.security.cert.CertificateFactory;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import javax.net.ssl.HttpsURLConnection;

/** APK updates are independent of WebView. Neither web content nor a feed can supply a URL or key. */
final class Updates {
    private static final String CHANNEL =
        "https://raw.githubusercontent.com/vorobjewsen30-max/unitok/main/releases/android/";
    private static final long INTERVAL = 6 * 60 * 60 * 1000L;
    static final int SETTINGS = 183;
    private static final ExecutorService JOBS = Executors.newSingleThreadExecutor();
    private final Activity host;
    private final SharedPreferences state;
    private final PackageManager pm;
    private boolean running, resumed, waiting, manual;
    private Release ready;
    private AlertDialog dialog;

    Updates(Activity activity) {
        host = activity;
        state = host.getSharedPreferences("unitok-releases", 0);
        pm = host.getPackageManager();
    }

    private PackageInfo installed() throws Exception {
        return pm.getPackageInfo(Release.APP, PackageManager.GET_SIGNING_CERTIFICATES);
    }

    private static byte[] signer(PackageInfo pkg) throws IOException {
        if (pkg == null || !Release.APP.equals(pkg.packageName) || pkg.signingInfo == null ||
            pkg.signingInfo.hasMultipleSigners()) throw new IOException("Package");
        Signature[] certificates = pkg.signingInfo.getSigningCertificateHistory();
        if (certificates == null || certificates.length == 0) throw new IOException("Signer");
        return certificates[certificates.length - 1].toByteArray();
    }

    private static void fetch(String name, OutputStream out, int limit) throws IOException {
        HttpsURLConnection c = (HttpsURLConnection)new URL(CHANNEL + name).openConnection();
        c.setConnectTimeout(8000);
        c.setReadTimeout(12000);
        c.setUseCaches(false);
        c.setInstanceFollowRedirects(false);
        c.setRequestProperty("Accept-Encoding", "identity");
        c.setRequestProperty("Cache-Control", "no-cache");
        try {
            if (c.getResponseCode() != 200 || c.getContentLengthLong() > limit) throw new IOException("HTTP");
            long deadline = android.os.SystemClock.elapsedRealtime() + 60000L;
            try (InputStream input = c.getInputStream()) {
                int n, count = 0;
                byte[] buf = new byte[16384];
                while ((n = input.read(buf)) != -1) {
                    if ((count += n) > limit || android.os.SystemClock.elapsedRealtime() > deadline)
                        throw new IOException("Limit");
                    out.write(buf, 0, n);
                }
            }
        } finally { c.disconnect(); }
    }

    private void verifyApk(File f, Release r) throws Exception {
        r.verifyFile(f);
        PackageInfo existing = installed();
        PackageInfo next = pm.getPackageArchiveInfo(f.getAbsolutePath(), PackageManager.GET_SIGNING_CERTIFICATES);
        if (!MessageDigest.isEqual(signer(existing), signer(next)) ||
            next.getLongVersionCode() != r.code || !r.version.equals(next.versionName) ||
            !r.isNew(existing.getLongVersionCode(), state.getLong("highest", 0)))
            throw new IOException("APK identity");
    }

    private File artifact(Release r) { return new File(UpdateFile.folder(host), r.hash + ".apk"); }

    private Release download() throws Exception {
        PackageInfo current = installed();
        PublicKey key = CertificateFactory.getInstance("X.509")
            .generateCertificate(new ByteArrayInputStream(signer(current))).getPublicKey();
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        fetch("stable.txt", buf, 4096);
        Release r = Release.verify(buf.toByteArray(), key, Server.ORIGIN, Server.SITE);
        long high = state.getLong("highest", 0);
        if (r.code < Math.max(high, current.getLongVersionCode()) ||
            (r.code == high && !r.hash.equals(state.getString("digest", ""))))
            throw new IOException("Stale release");
        if (!state.edit().putLong("highest", r.code).putString("digest", r.hash).commit())
            throw new IOException("Version state");
        File folder = UpdateFile.folder(host);
        if (!folder.isDirectory() && !folder.mkdirs()) throw new IOException("Storage");
        File file = artifact(r);
        boolean newer = r.isNew(current.getLongVersionCode(), high);
        File[] old = folder.listFiles();
        if (old != null) for (File f : old) if (!newer || !f.equals(file)) f.delete();
        if (!newer) return null;
        if (file.isFile()) {
            try { verifyApk(file, r); return r; }
            catch (Exception invalidCache) { if (!file.delete()) throw invalidCache; }
        }
        File tmp = File.createTempFile("download-", ".apk", host.getCacheDir());
        try {
            try (FileOutputStream stream = new FileOutputStream(tmp)) {
                fetch(r.filename(), stream, r.size);
                stream.getFD().sync();
            }
            verifyApk(tmp, r);
            if (!tmp.renameTo(file)) throw new IOException("Cache");
        } finally { tmp.delete(); }
        return r;
    }

    private void notifyUser(String message) {
        if (resumed) Toast.makeText(host, message, Toast.LENGTH_SHORT).show();
    }
    void check(boolean explicit) {
        if (!resumed || waiting || dialog != null) return;
        if (explicit) {
            manual = true;
            notifyUser("Проверяем обновления…");
        }
        if (running) return;
        long age = System.currentTimeMillis() - state.getLong("checked", 0);
        if (!explicit && age >= 0 && age < INTERVAL) return;
        running = true;
        JOBS.execute(() -> {
            try {
                Release found = download();
                state.edit().putLong("checked", System.currentTimeMillis()).apply();
                host.runOnUiThread(() -> {
                    running = false;
                    ready = found;
                    if (manual && found == null) notifyUser("Установлена последняя версия Unitok");
                    manual = false;
                    offer();
                });
            } catch (Exception e) {
                host.runOnUiThread(() -> {
                    running = false;
                    if (manual) notifyUser("Не удалось проверить обновление. Повторите позже.");
                    manual = false;
                });
            }
        });
    }

    private void offer() {
        if (!resumed || ready == null || waiting || dialog != null || host.isFinishing() || host.isDestroyed()) return;
        Release r = ready;
        dialog = new AlertDialog.Builder(host)
            .setIcon(R.drawable.brand).setTitle("Unitok " + r.version)
            .setMessage("Обновление загружено и проверено. Установить его сейчас? Android может запросить разрешение на установку из Unitok.")
            .setPositiveButton("Установить", (d, w) -> request(r))
            .setNegativeButton("Позже", (d, w) -> ready = null)
            .setOnCancelListener(d -> ready = null)
            .setOnDismissListener(d -> dialog = null).show();
    }

    private void request(Release r) {
        try {
            if (pm.canRequestPackageInstalls()) { install(r); return; }
            waiting = true;
            host.startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:" + Release.APP)), SETTINGS);
        } catch (RuntimeException e) {
            waiting = false;
            ready = null;
            notifyUser("Установка недоступна на этом устройстве");
        }
    }

    void returnedFromSettings() {
        if (!waiting) return;
        waiting = false;
        if (ready != null && pm.canRequestPackageInstalls()) install(ready);
        else ready = null;
    }

    private void install(Release r) {
        ready = null;
        running = true;
        JOBS.execute(() -> {
            try {
                verifyApk(artifact(r), r);
                host.runOnUiThread(() -> {
                    running = false;
                    if (host.isFinishing() || host.isDestroyed()) return;
                    if (!resumed) { ready = r; return; }
                    try {
                        host.startActivity(new Intent(Intent.ACTION_VIEW)
                            .setDataAndType(UpdateFile.uri(r), UpdateFile.MIME)
                            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION));
                    } catch (RuntimeException e) { notifyUser("Системный установщик недоступен"); }
                });
            } catch (Exception e) {
                host.runOnUiThread(() -> { running = false; notifyUser("Файл не прошёл проверку. Установка отменена."); });
            }
        });
    }

    void resume() { resumed = true; if (ready != null) offer(); else check(false); }
    void pause() { resumed = false; }
    void close() { resumed = false; if (dialog != null) dialog.dismiss(); }
}
