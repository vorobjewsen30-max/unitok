package app.stasya.unitok;

import android.app.Activity;
import android.app.DownloadManager;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.webkit.*;
import android.widget.*;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.URL;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONObject;

/** Single-origin client. No JavaScript bridge or arbitrary URL input. */
public final class MainActivity extends Activity {
    private static final String BASE = Server.ORIGIN;
    private static final String SITE = Server.SITE;
    private static final int PICK = 121;
    private static final int BG = Color.rgb(12, 12, 14);
    private WebView web;
    private FrameLayout root;
    private LinearLayout cover;
    private TextView title, info, retry;
    private ValueCallback<Uri[]> picker;
    private int generation;
    private Updates updates;
    private volatile boolean legacyUI;
    private boolean failed;
    private int dp(int px){ return Math.round(px*getResources().getDisplayMetrics().density); }
    private TextView label(String text,int sp,int color){
        TextView t=new TextView(this);
        t.setGravity(Gravity.CENTER);
        t.setText(text); t.setTextColor(color); t.setTextSize(sp);
        t.setPadding(dp(18),dp(10),dp(18),dp(6));return t;
    }
    private void notice(String text){Toast.makeText(this,text,Toast.LENGTH_SHORT).show();}
    private boolean internal(Uri uri) {
        return uri!=null && "https".equals(uri.getScheme()) &&
          Uri.parse(BASE).getEncodedAuthority().equalsIgnoreCase(uri.getEncodedAuthority()) &&
          uri.getUserInfo()==null;
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        updates = new Updates(this);
        root = new FrameLayout(this);
        root.setBackgroundColor(BG);
        if (Build.VERSION.SDK_INT >= 35) {
            root.setOnApplyWindowInsetsListener((v,wi)->{
                android.graphics.Insets insets=wi.getInsets(WindowInsets.Type.systemBars()|
                    WindowInsets.Type.displayCutout()|WindowInsets.Type.ime());
                v.setPadding(insets.left,insets.top,insets.right,insets.bottom);
                return WindowInsets.CONSUMED;
            });
        }
        WebView.setWebContentsDebuggingEnabled(false);
        web=new WebView(this);
        root.addView(web,new FrameLayout.LayoutParams(-1,-1));
        cover=new LinearLayout(this);
        cover.setOrientation(LinearLayout.VERTICAL);
        cover.setGravity(Gravity.CENTER); cover.setBackgroundColor(BG);
        cover.setClickable(true);
        ImageView mark=new ImageView(this);mark.setImageResource(R.drawable.brand);
        cover.addView(mark,dp(82),dp(82));
        title=label("Unitok",32,Color.WHITE);
        title.setTypeface(Typeface.DEFAULT,Typeface.BOLD);cover.addView(title);
        info=label("",15,0xffb5b5bf);cover.addView(info);
        retry=label("Повторить",16,0xffff754d);
        retry.setOnClickListener(v->connect());cover.addView(retry);
        root.addView(cover,new FrameLayout.LayoutParams(-1,-1));
        setContentView(root);

        WebSettings s=web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(true);
        s.setJavaScriptCanOpenWindowsAutomatically(false);
        s.setSupportMultipleWindows(false);
        s.setGeolocationEnabled(false);
        s.setSafeBrowsingEnabled(true);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        try {
            String version = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
            s.setUserAgentString(s.getUserAgentString()+" UnitokAndroid/"+version);
        } catch (android.content.pm.PackageManager.NameNotFoundException e) { throw new IllegalStateException(e); }
        CookieManager.getInstance().setAcceptThirdPartyCookies(web,false);
        web.setBackgroundColor(BG);
        web.setOverScrollMode(View.OVER_SCROLL_NEVER);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView w,WebResourceRequest r){
                Uri uri=r.getUrl();
                if (internal(uri))return false;
                if (r.isForMainFrame() && r.hasGesture() && "unitok-action://update".equals(uri.toString())
                    && internal(Uri.parse(w.getUrl()))) {
                    updates.check(true);
                    return true;
                }
                if (r.isForMainFrame() && r.hasGesture() && "unitok-action".equals(uri.getScheme())
                    && "share".equals(uri.getHost()) && uri.getPath()!=null
                    && uri.getPath().matches("/[1-9][0-9]{0,17}")){
                    String link=BASE+"/p"+uri.getPath();
                    Intent share=new Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT,link);
                    startActivity(Intent.createChooser(share,"Поделиться через"));
                }
                return true;
            }
            @Override public WebResourceResponse shouldInterceptRequest(WebView w,WebResourceRequest r) {
                Uri u=r.getUrl();
                // Only 1.0 servers lack the new audio defaults. Use the signed UI until they upgrade.
                if (legacyUI && internal(u) && "GET".equals(r.getMethod()) && u.getQuery()==null &&
                    ("/static/app.js".equals(u.getPath()) || "/static/icons.js".equals(u.getPath())
                    || "/static/app.css".equals(u.getPath()))) {
                    String name = u.getLastPathSegment();
                    try {
                        return new WebResourceResponse(name.endsWith(".js") ? "application/javascript" : "text/css",
                            "UTF-8", 200, "OK", java.util.Collections.singletonMap("Cache-Control", "no-store"),
                            getAssets().open(name));
                    } catch (java.io.IOException ignored) {}
                }
                if (internal(u) || "blob".equals(u.getScheme()) || "data".equals(u.getScheme()))return null;
                return new WebResourceResponse("text/plain","utf-8",403,"Blocked",null,null);
            }
            @Override public void onReceivedError(WebView w,WebResourceRequest r,WebResourceError e) {
                if(r.isForMainFrame())fail("Проверьте интернет и повторите попытку.");
            }
            @Override public void onReceivedHttpError(WebView w,WebResourceRequest r,WebResourceResponse e){
                if(r.isForMainFrame())fail("Сервер временно недоступен.");
            }
            @Override public void onPageFinished(WebView w,String url){
                if(!failed && internal(Uri.parse(url))){
                    cover.animate().alpha(0).setDuration(240).withEndAction(()->cover.setVisibility(View.GONE)).start();
                    CookieManager.getInstance().flush();
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient(){
            @Override public boolean onShowFileChooser(WebView w,ValueCallback<Uri[]> cb,FileChooserParams params) {
                if(!internal(Uri.parse(w.getUrl())))return false;
                if(picker!=null)picker.onReceiveValue(null);
                picker=cb;
                Intent i=new Intent(Intent.ACTION_OPEN_DOCUMENT);
                boolean photos=params.getAcceptTypes().length>0;
                for (String type:params.getAcceptTypes()) if (!type.trim().startsWith("image/")) photos=false;
                i.setType(photos ? "image/*" : "*/*");i.addCategory(Intent.CATEGORY_OPENABLE);
                if(!photos)i.putExtra(Intent.EXTRA_MIME_TYPES,new String[]{"video/*","image/*"});
                i.putExtra(Intent.EXTRA_ALLOW_MULTIPLE,false);
                try{startActivityForResult(i,PICK);}catch(Exception e){
                    picker.onReceiveValue(null);picker=null;notice("Нет приложения для выбора файлов");
                }
                return true;
            }
            @Override public void onPermissionRequest(PermissionRequest request){request.deny();}
        });
        web.setDownloadListener((url,ua,content,mime,bytes)->{
            Uri u=Uri.parse(url);
            if(!internal(u) || u.getPath()==null || !u.getPath().matches("/media/[1-9][0-9]{0,17}/download"))return;
            boolean movie="video/mp4".equalsIgnoreCase(mime);
            if(!movie && !"image/jpeg".equalsIgnoreCase(mime))return;
            String name="Unitok-"+u.getPathSegments().get(1)+"-"+System.currentTimeMillis()+(movie?".mp4":".jpg");
            DownloadManager.Request r=new DownloadManager.Request(u).setTitle(name).setMimeType(mime)
                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS,name);
            String cookies=CookieManager.getInstance().getCookie(BASE+"/");
            if(cookies!=null)r.addRequestHeader("Cookie",cookies);
            try{getSystemService(DownloadManager.class).enqueue(r);notice("Загрузка началась");}
            catch(Exception e){notice("Не удалось начать загрузку");}
        });
        connect();
    }
    private void connect(){
        final int request=++generation;
        failed=false;
        cover.animate().cancel();cover.setAlpha(1);cover.setVisibility(View.VISIBLE);
        info.setText("Подключаемся…");retry.setVisibility(View.GONE);
        new Thread(()->{
            HttpsURLConnection c=null;
            try{
                c=(HttpsURLConnection)new URL(BASE+"/health").openConnection();
                c.setConnectTimeout(9000);c.setReadTimeout(7000);
                c.setInstanceFollowRedirects(false);c.setUseCaches(false);
                if(c.getResponseCode()!=200)throw new java.io.IOException();
                try(InputStream input=c.getInputStream();ByteArrayOutputStream bytes=new ByteArrayOutputStream()){
                    byte[] buf=new byte[512];int length;
                    while((length=input.read(buf))!=-1){if(bytes.size()+length>4096)throw new java.io.IOException();bytes.write(buf,0,length);}
                    JSONObject obj=new JSONObject(bytes.toString("UTF-8"));
                    if(!SITE.equals(obj.optString("site"))||!BASE.equals(obj.optString("origin"))||
                       !"unitok".equals(obj.optString("app"))||!"ready".equals(obj.optString("status")))
                        throw new java.io.IOException();
                }
                boolean legacy = c.getHeaderField("X-Unitok-UI") == null;
                runOnUiThread(()->{if(generation==request && !isDestroyed()){
                    legacyUI=legacy;
                    web.loadUrl(BASE+"/");
                }});
            }catch(Exception e){
                runOnUiThread(()->{if(generation==request && !isDestroyed())fail("Не удалось подтвердить подключение к Unitok. Проверьте сеть.");});
            }finally{if(c!=null)c.disconnect();}
        },"Unitok-connection").start();
    }
    private void fail(String text){
        failed=true;cover.animate().cancel();cover.setVisibility(View.VISIBLE);cover.setAlpha(1);
        info.setText(text);retry.setVisibility(View.VISIBLE);
    }
    @Override protected void onActivityResult(int request,int result,Intent data){
        super.onActivityResult(request,result,data);
        if(request==Updates.SETTINGS){updates.returnedFromSettings();return;}
        if(request==PICK && picker!=null){
            Uri chosen=result==RESULT_OK&&data!=null?data.getData():null;
            Uri[] uris=null;
            if(chosen!=null&&"content".equals(chosen.getScheme())){
                try{
                    String type=getContentResolver().getType(chosen);
                    if(type!=null&&(type.startsWith("image/")||type.startsWith("video/")))uris=new Uri[]{chosen};
                }catch(SecurityException ignored){}
            }
            picker.onReceiveValue(uris);picker=null;
        }
    }
    @Override public void onBackPressed(){
        web.evaluateJavascript("typeof window.unitokBack==='function' && window.unitokBack()",value->{
            if(!"true".equals(value)){
                if(web.canGoBack())web.goBack();else finish();
            }
        });
    }
    @Override public void onPause(){updates.pause();web.onPause();CookieManager.getInstance().flush();super.onPause();}
    @Override public void onResume(){super.onResume();web.onResume();updates.resume();}
    @Override public void onDestroy(){
        updates.close();
        generation++;
        if(picker!=null){picker.onReceiveValue(null);picker=null;}
        root.removeView(web);web.destroy();super.onDestroy();
    }
}
