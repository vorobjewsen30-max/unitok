package app.stasya.unitok;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import java.io.File;
import java.io.FileNotFoundException;

/** Non-exported. The installer receives a temporary read grant to exactly one verified APK. */
public final class UpdateFile extends ContentProvider {
    static final String PREFIX = "content://" + Release.APP + ".updates/";
    static final String MIME = "application/vnd.android.package-archive";
    static File folder(Context context) { return new File(context.getCacheDir(), "verified-updates"); }
    static Uri uri(Release r) { return Uri.parse(PREFIX + r.hash + ".apk"); }

    private File resolve(Uri uri) {
        String raw = uri.toString();
        if (!raw.startsWith(PREFIX)) return null;
        String name = raw.substring(PREFIX.length());
        if (!name.matches("[0-9a-f]{64}\\.apk")) return null;
        File file = new File(folder(getContext()), name);
        return file.isFile() ? file : null;
    }
    @Override public boolean onCreate() { return true; }
    @Override public String getType(Uri uri) { return resolve(uri) != null ? MIME : null; }
    @Override public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        File f = resolve(uri);
        if (!"r".equals(mode) || f == null) throw new FileNotFoundException();
        return ParcelFileDescriptor.open(f, ParcelFileDescriptor.MODE_READ_ONLY);
    }
    @Override public Cursor query(Uri uri, String[] columns, String where, String[] args, String order) {
        File f = resolve(uri);
        if (f == null) return null;
        if (columns == null) columns = new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE};
        MatrixCursor cursor = new MatrixCursor(columns);
        MatrixCursor.RowBuilder row = cursor.newRow();
        for (String column : columns) {
            if (OpenableColumns.DISPLAY_NAME.equals(column)) row.add("Unitok.apk");
            else if (OpenableColumns.SIZE.equals(column)) row.add(f.length());
            else row.add(null);
        }
        return cursor;
    }
    @Override public Uri insert(Uri u, ContentValues cv) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri u, ContentValues cv, String s, String[] a) { throw new UnsupportedOperationException(); }
    @Override public int delete(Uri u, String s, String[] a) { throw new UnsupportedOperationException(); }
}
