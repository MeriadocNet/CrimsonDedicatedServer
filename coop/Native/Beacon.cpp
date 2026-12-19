#include "Beacon.h"
#include <objidl.h>
#include <gdiplus.h>
#include <algorithm>
#include <cmath>
#include <cwchar>

namespace coop {
namespace {
using namespace Gdiplus;

struct Projection { float x,y,depth; };
Projection Project(const Camera& c,int w,int h,float x,float y,float z) {
    x-=c.pos[0]; y-=c.pos[1]; z-=c.pos[2];
    auto axis = [&](const float* a){return x*a[0]+y*a[1]+z*a[2];};
    float depth=axis(c.forward);
    if (!(depth>0.25f)) return {0,0,-1};
    return {w*0.5f*(1+c.p00*axis(c.right)/depth),
            h*0.5f*(1-c.p11*axis(c.up)/depth),depth};
}

void Segment(Graphics& g,Color color,float width,float x,float y,float u,float v) {
    Pen line(color,width);
    line.SetStartCap(LineCapRound);
    line.SetEndCap(LineCapRound);
    g.DrawLine(&line,x,y,u,v);
}

// Screen overlay only. The apparent height and foot contact follow the current camera.
void DrawFigure(Graphics& g,float h,float stride,float facing, bool paused,bool marker,Color accent) {
    using namespace Gdiplus;
    Pen ring(accent,1.8f);
    g.DrawEllipse(&ring,-h*.29f,-h*.055f,h*.58f,h*.11f);
    g.ScaleTransform(h/100.f,h/100.f);
    if (marker) {
        SolidBrush glow(Color(120,accent.GetR(),accent.GetG(),accent.GetB()));
        PointF flag[]{{0,-85},{25,-73},{0,-60}};
        g.FillPolygon(&glow,flag,3);
        Segment(g,accent,2.5f,0,0,0,-85);
        return;
    }
    if (h<35) {
        PointF diamond[]{{0,-105},{21,-70},{0,-35},{-21,-70}};
        SolidBrush fill(accent);
        g.FillPolygon(&fill,diamond,4);
        return;
    }
    const float sinA=std::sin(facing), cosA=std::cos(facing);
    Color shadow(200,10,33,41);
    Color sea(180,57,184,172);
    float bob=paused ? 0 : std::abs(stride)*-2.f;
    for (float side : {-1.f,1.f}) {
        float kneeX = side*7*cosA + (3+side*stride*6)*sinA;
        float stepX = side*(7*cosA + stride*17*sinA);
        float footY = -3-std::max(0.f,side*stride*6);
        Segment(g,shadow,10,side*6*cosA,-45,kneeX,-25);
        Segment(g,shadow,8,kneeX,-25,stepX,footY);
        Segment(g,accent,3,kneeX,-25,stepX,footY);
        Segment(g,accent,4,stepX,footY,stepX+5*sinA,footY);
    }
    g.TranslateTransform(0,bob);
    PointF coat[]{{-15,-76},{0,-83},{15,-76},{10,-55},{16,-34},{-4,-40},{-17,-29},{-10,-55}};
    SolidBrush body(sea),hood(shadow),trim(accent);
    g.FillPolygon(&body,coat,8);
    Pen border(accent,1.6f);
    g.DrawPolygon(&border,coat,8);
    for (float side : {-1.f,1.f}) {
        float shoulder = side*14*cosA, elbow = side*17*cosA-6*sinA;
        float hand = side*17*cosA-side*stride*20*sinA;
        Segment(g,shadow,7,shoulder,-74,elbow,-60);
        Segment(g,accent,3,shoulder,-74,elbow,-60);
        Segment(g,accent,5,elbow,-60,hand,-47);
    }
    g.FillEllipse(&hood,-9,-98,18,20);
    g.DrawEllipse(&border,-9,-98,18,20);
    g.FillEllipse(&trim,sinA*5-3,-90.f,6.f,3.f);
    Segment(g,accent,3,-11,-73,11,-78);
    Segment(g,accent,2,-8,-52,8,-52);
}

void Artwork(HDC screen,HWND window,int left,int top,int width,int height,
             const Peer& peer,float h,float distance,float phase,float facing,bool marker) {
    BITMAPINFO info{};
    auto& header=info.bmiHeader;
    header.biSize=sizeof(header); header.biWidth=width; header.biHeight=-height;
    header.biPlanes=1; header.biBitCount=32; header.biCompression=BI_RGB;
    void* pixels{};
    HBITMAP dib=CreateDIBSection(screen,&info,DIB_RGB_COLORS,&pixels,nullptr,0);
    if (!dib) return;
    HDC dc=CreateCompatibleDC(screen);
    HGDIOBJ previous=SelectObject(dc,dib);
    {
        Bitmap texture(width,height,width*4,PixelFormat32bppPARGB,static_cast<BYTE*>(pixels));
        Graphics g(&texture);
        g.Clear(Color(0,0,0,0));
        g.SetSmoothingMode(SmoothingModeAntiAlias);
        g.SetTextRenderingHint(TextRenderingHintAntiAliasGridFit);
        const Color accent=marker ? Color(250,255,200,98) : peer.paused ? Color(220,182,190,203) : Color(245,122,253,223);
        auto saved=g.Save();
        g.TranslateTransform(width*.5f,height-h*.07f-4);
        DrawFigure(g,h,phase,facing,!!peer.paused,marker,accent);
        g.Restore(saved);
        SolidBrush plaque(Color(206,12,22,29)), ink(Color(255,247,248,239)),fill(accent);
        wchar_t caption[80]{};
        swprintf_s(caption,L"%s  ·  %.0f m%s",marker ? L"集合点" : peer.name,
            distance,peer.paused ? L"  暂停" : L"");
        Font font(L"Microsoft YaHei UI",14,FontStyleBold,UnitPixel);
        StringFormat fmt;
        fmt.SetAlignment(StringAlignmentCenter);
        fmt.SetLineAlignment(StringAlignmentCenter);
        fmt.SetFormatFlags(StringFormatFlagsNoWrap);
        fmt.SetTrimming(StringTrimmingEllipsisCharacter);
        RectF box;
        g.MeasureString(caption,-1,&font,PointF{},&box);
        auto w=std::clamp(box.Width+20.f,96.f,width-4.f);
        RectF label((width-w)*.5f,1,w,25);
        g.FillRectangle(&plaque,label);
        g.DrawString(caption,-1,&font,label,&fmt,&ink);
        if (peer.life>=0 && !marker) g.FillRectangle(&fill,label.X,26.f,w*peer.life,2.5f);
    }
    POINT pos{left,top},origin{};
    SIZE size{width,height};
    BLENDFUNCTION blend{AC_SRC_OVER,0,255,AC_SRC_ALPHA};
    UpdateLayeredWindow(window,screen,&pos,&size,dc,&origin,0,&blend,ULW_ALPHA);
    SelectObject(dc,previous);
    DeleteDC(dc); DeleteObject(dib);
}
}

Overlay::Overlay() {
    Gdiplus::GdiplusStartupInput input;
    Gdiplus::GdiplusStartup(&token,&input,nullptr);
}
Overlay::~Overlay() {
    for (auto& tile:tiles) if(tile.window) DestroyWindow(tile.window);
    if (token) Gdiplus::GdiplusShutdown(token);
}
void Overlay::Paint(Tile& t,const Camera& c,const Sample& me,const Peer& p,int left,int top,int w,int h) {
    bool mark=p.id<0;
    auto now=GetTickCount64();
    float dx=p.x-t.x,dy=p.y-t.y,dz=p.z-t.z;
    float motion=std::sqrt(dx*dx+dy*dy+dz*dz);
    if (t.owner!=p.id || now-t.last>500 || motion>8 || mark) {
        t.x=p.x; t.y=p.y; t.z=p.z; t.phase=0; motion=0;
    } else {
        float a=1-std::exp(-static_cast<float>(now-t.last)/44.f);
        t.x+=a*dx; t.y+=a*dy; t.z+=a*dz;
        t.phase=std::fmod(t.phase+motion*a*3.6f,6.2831853f);
    }
    t.owner=p.id; t.last=now;
    auto feet=Project(c,w,h,t.x,t.y,t.z);
    auto head=Project(c,w,h,t.x,t.y+1.82f,t.z);
    float dist=std::hypot(t.x-me.x,t.y-me.y,t.z-me.z);
    if (feet.depth<0 || head.depth<0 || feet.x<0 || feet.x>w || feet.y<0 || feet.y>h ||
        dist>1200.f || (!mark && dist<.4f)) {
        if (t.window) ShowWindow(t.window,SW_HIDE);
        return;
    }
    float height=std::clamp(feet.y-head.y,18.f,std::min(720.f,h*.72f));
    int width=std::max(260,static_cast<int>(height*.7f)), sizeY=static_cast<int>(1.08f*height)+44;
    if (!t.window) t.window=CreateWindowExW(WS_EX_LAYERED|WS_EX_TRANSPARENT|WS_EX_NOACTIVATE|
        WS_EX_TOOLWINDOW|WS_EX_TOPMOST,L"STATIC",L"",WS_POPUP,0,0,0,0,nullptr,nullptr,GetModuleHandleW(nullptr),nullptr);
    if (!t.window) return;
    HDC dc=GetDC(nullptr);
    Artwork(dc,t.window,left+static_cast<int>(feet.x)-width/2,top+static_cast<int>(feet.y-height)-39,
        width,sizeY,p,height,dist,p.paused ? 0:std::sin(t.phase)*std::min(1.f,motion*6),
        p.yaw-std::atan2(c.forward[0],c.forward[2]),mark);
    ReleaseDC(nullptr,dc);
    ShowWindow(t.window,SW_SHOWNOACTIVATE);
}

void Overlay::Draw(HWND game,const Sample& me,const Frame& frame,const Point& mark) {
    RECT rc{};
    POINT pt{};
    Camera cam;
    size_t used=0;
    if (token && game && (frame.count || frame.marked) && !me.paused && GetClientRect(game,&rc) &&
        rc.right>=160 && rc.bottom>=120 && ClientToScreen(game,&pt) && ReadCamera(cam,me)) {
        for (int i=0;i<frame.count;++i) {
            const auto& peer=frame.peers[i];
            if (peer.scene==me.scene)
                Paint(tiles[used++],cam,me,peer,pt.x,pt.y,rc.right,rc.bottom);
        }
        if (frame.marked && mark.scene==me.scene) {
            Peer goal{-1,mark.scene,mark.x,mark.y,mark.z,0,-1,0,{}};
            Paint(tiles[used++],cam,me,goal,pt.x,pt.y,rc.right,rc.bottom);
        }
    }
    for (;used<tiles.size();++used) if(tiles[used].window) ShowWindow(tiles[used].window,SW_HIDE);
}
}


