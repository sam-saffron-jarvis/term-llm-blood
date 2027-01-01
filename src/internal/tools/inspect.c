#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define SOURCE_LIMIT (256u << 20)
#define JPEG_LIMIT (1u << 20) // Match the host raw attachment budget.
#define MAX_TIME_MS 86400000L

static const char *media_format(const unsigned char *p,size_t n){
    if(n>=12 && !memcmp(p+4,"ftyp",4)) return "mov";
    if(n>=4 && !memcmp(p,"\x1a\x45\xdf\xa3",4)) return "matroska";
    if(n>=12 && (!memcmp(p,"RIFF",4) || !memcmp(p,"RF64",4)) && !memcmp(p+8,"WAVE",4)) return "wav";
    if(n>=4 && !memcmp(p,"OggS",4)) return "ogg";
    if(n>=4 && !memcmp(p,"fLaC",4)) return "flac";
    if(n>=4 && (!memcmp(p,"ID3",3) || (p[0]==0xff && (p[1]&0xe0)==0xe0 && (p[1]&0x06)))) return "mp3";
    return NULL;
}

static bool limit_memory(const struct rlimit *limit){
#ifdef __APPLE__
    // Darwin refuses an address-space limit below what is already mapped.
    // The CPU, time, output and allocation limits still apply.
    (void)limit;
    return true;
#else
    return setrlimit(RLIMIT_AS,limit)==0;
#endif
}

static int private_fd(const char *name){
    int fd=memfd_create(name,MFD_CLOEXEC|MFD_ALLOW_SEALING);
    if(fd>=0 && fd<=STDERR_FILENO){
        int dup=fcntl(fd,F_DUPFD_CLOEXEC,STDERR_FILENO+1);
        close(fd); fd=dup;
    }
    return fd;
}

static bool write_media(int fd,const char *buf,size_t len){
    while(len){
        ssize_t n=write(fd,buf,len);
        if(n<0 && errno==EINTR) continue;
        if(n<=0) return false;
        buf+=n; len-=(size_t)n;
    }
    return fcntl(fd,F_ADD_SEALS,F_SEAL_WRITE|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_SEAL)==0;
}

// Unlike lt_exec's text capture, the private output descriptor preserves JPEG
// bytes unchanged. No caller-provided path or inherited app fd reaches FFmpeg.
static unsigned char *decoder(int in,char *const argv[],unsigned int seconds,size_t limit,size_t *len,const char **err){
    *err="media decoder failed or exceeded its resource limits";
    int out=private_fd("inspect-result");
    if(out<0) return NULL;
    unsigned char *buf=NULL;
    struct timespec begin,now;
    if(lseek(in,0,SEEK_SET)<0 || clock_gettime(CLOCK_MONOTONIC,&begin)<0) goto done;
    pid_t child=fork();
    if(child<0) goto done;
    if(!child){
        const struct rlimit file_limit={limit,limit}, cpu_limit={seconds,seconds}, core_limit={0,0};
        const struct rlimit memory_limit={768u<<20,768u<<20};
        char *const env[]={"LANG=C","LC_ALL=C",NULL};
        if(dup2(in,STDIN_FILENO)<0 || dup2(out,STDOUT_FILENO)<0) _exit(126);
        int quiet=open("/dev/null",O_WRONLY|O_CLOEXEC);
        if(quiet<0 || (quiet==STDERR_FILENO && fcntl(quiet,F_SETFD,0)<0) ||
           dup2(quiet,STDERR_FILENO)<0 ||
           close_range(3,UINT_MAX,0)<0 || setrlimit(RLIMIT_FSIZE,&file_limit)<0 ||
           setrlimit(RLIMIT_CPU,&cpu_limit)<0 || setrlimit(RLIMIT_CORE,&core_limit)<0 ||
           !limit_memory(&memory_limit)) _exit(126);
        execve(argv[0],argv,env);
        _exit(127);
    }
    int status;
    for(;;){
        pid_t got=waitpid(child,&status,WNOHANG);
        if(got==child) break;
        if(got<0 && errno!=EINTR) goto done;
        if(clock_gettime(CLOCK_MONOTONIC,&now)<0 ||
           (now.tv_sec-begin.tv_sec)*1000+(now.tv_nsec-begin.tv_nsec)/1000000 >= (long)seconds*1000){
            kill(child,SIGKILL);
            while(waitpid(child,&status,0)<0 && errno==EINTR) {}
            goto done;
        }
        const struct timespec pause={0,10000000};
        nanosleep(&pause,NULL);
    }
    struct stat st;
    if(!WIFEXITED(status) || WEXITSTATUS(status) || fstat(out,&st)<0 ||
       st.st_size<0 || (uintmax_t)st.st_size>=limit) goto done;
    *len=(size_t)st.st_size;
    buf=malloc(*len+1);
    if(!buf) goto done;
    for(size_t pos=0;pos<*len;){
        ssize_t n=pread(out,buf+pos,*len-pos,(off_t)pos);
        if(n<0 && errno==EINTR) continue;
        if(n<=0){ free(buf); buf=NULL; goto done; }
        pos+=(size_t)n;
    }
    buf[*len]=0;
    *err=NULL;
done:
    close(out);
    return buf;
}

static void decoder_input(char **argv,int *count,const char *format){
    char *const common[]={"-f",(char *)format,"-format_whitelist",(char *)format,
        "-protocol_whitelist","fd","-max_streams","12","-probesize","4194304",
        "-analyzeduration","3000000","-threads","1","-max_pixels","16777216","-max_samples","1048576"};
    for(size_t i=0;i<sizeof(common)/sizeof(*common);i++) argv[(*count)++]=common[i];
    if(!strcmp(format,"mov")){
        argv[(*count)++]="-enable_drefs"; argv[(*count)++]="0";
        argv[(*count)++]="-use_absolute_path"; argv[(*count)++]="0";
    }
}

static const char *safe_token(json_t *o,const char *key,const char *alphabet){
    json_t *v=json_object_get(o,key);
    const char *s=json_string_value(v);
    size_t n=json_string_length(v);
    return s && n && n<=48 && strspn(s,alphabet)==n ? s : NULL;
}

static long duration_ms(json_t *probe){
    const char *s=safe_token(json_object_get(probe,"format"),"duration","0123456789.");
    if(!s) return 0;
    long whole=0,frac=0,place=100;
    while(*s>='0' && *s<='9'){
        whole=whole*10+(*s++-'0');
        if(whole>MAX_TIME_MS/1000) return 0;
    }
    if(*s=='.') for(s++;*s;s++){
        if(*s=='.') return 0;
        if(place){ frac+=(*s-'0')*place; place/=10; }
        else if(*s!='0'){
            frac++;
            while(*++s) if(*s=='.') return 0;
            break;
        }
    }
    long total=whole*1000+frac;
    return total<=MAX_TIME_MS ? total : 0;
}

// Parse concatenated FFmpeg MJPEG frames, skipping marker payloads and stuffed
// entropy bytes. Validate the entire batch before attaching anything.
static size_t jpeg_length(const unsigned char *p,size_t n,long w,long h){
    if(n<2 || p[0]!=0xff || p[1]!=0xd8) return 0;
    bool entropy=false,dimensions=false;
    for(size_t i=2;i<n;){
        if(entropy && p[i]!=0xff){ i++; continue; }
        if(p[i++]!=0xff) return 0;
        while(i<n && p[i]==0xff) i++;
        if(i==n) return 0;
        unsigned char marker=p[i++];
        if(entropy && (!marker || (marker>=0xd0 && marker<=0xd7))) continue;
        if(marker==0xd9) return dimensions && entropy ? i : 0;
        entropy=false;
        if(marker==0xd8 || marker<0xc0 || n-i<2) return 0;
        size_t block=(size_t)p[i]*256+p[i+1];
        if(block<2 || block>n-i) return 0;
        if(marker==0xc0 || marker==0xc1 || marker==0xc2){
            if(block<8 || p[i+3]*256L+p[i+4]!=h || p[i+5]*256L+p[i+6]!=w) return 0;
            dimensions=true;
        }
        if(marker==0xda) entropy=true;
        i+=block;
    }
    return 0;
}

LT_TOOL(inspect_media){
    static const char codec_chars[]="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-";
    const char *path=lt_str(args,"path"), *mode=lt_str(args,"mode");
    json_t *audio_arg=json_object_get(args,"include_audio");
    *err="invalid inspect_media arguments";
    if(!json_is_object(args) || !path || !*path || strlen(path)!=json_string_length(json_object_get(args,"path")) ||
       strstr(path,"://") || !strncmp(path,"//",2) || !strncmp(path,"\\\\",2) ||
       (json_object_get(args,"mode") && (!mode || strlen(mode)!=json_string_length(json_object_get(args,"mode")))) ||
       (mode && strcmp(mode,"metadata") && strcmp(mode,"read")) ||
       (audio_arg && !json_is_boolean(audio_arg))) return NULL;
    const char *colon=strchr(path,':'), *slash=strchr(path,'/');
    if(colon && (!slash || colon<slash)) return NULL;
    bool read_mode=mode && !strcmp(mode,"read");
    const char *keys[]={"start_ms","end_ms","fps","max_width","max_height"};
    for(size_t i=0;i<sizeof(keys)/sizeof(*keys);i++){
        json_t *v=json_object_get(args,keys[i]);
        if(v && (!read_mode || !json_is_integer(v))) return NULL;
    }
    if(json_is_true(audio_arg)){
        *err="inspect_media audio samples are not supported by this CLI; use metadata or JPEG sampling";
        return NULL;
    }
    long start=lt_int(args,"start_ms",-1),end=lt_int(args,"end_ms",-1),fps=lt_int(args,"fps",1);
    long width=lt_int(args,"max_width",480),height=lt_int(args,"max_height",480),frames=0;
    if(read_mode){
        if(start<0 || end<=start || end>MAX_TIME_MS || end-start>12000 || fps<1 || fps>12 ||
           width<1 || width>640 || height<1 || height>640) return NULL;
        frames=((end-start)*fps+999)/1000;
        if(frames>12){ *err="inspect_media allows at most 12 frames per read"; return NULL; }
    }

    char *approved=lt_path(path,false,false,err);
    if(!approved) return NULL;
    size_t size;
    char *bytes=lt_load(approved,SOURCE_LIMIT,&size,err);
    free(approved);
    if(!bytes) return NULL;
    const char *format=media_format((unsigned char *)bytes,size);
    if(!format){
        free(bytes);
        *err="unsupported media format; use self-contained MP4, WebM, MP3, WAV, Ogg, FLAC or M4A";
        return NULL;
    }
    int input=private_fd("inspect-source");
    bool ready=input>=0 && write_media(input,bytes,size);
    free(bytes);
    char *result=NULL;
    json_t *probe=NULL;
    unsigned char *jpeg=NULL;
    if(!ready){ *err="could not create private media input"; goto done; }

    char *argv[72]={"/usr/bin/ffprobe","-hide_banner","-v","error","-cpucount","1","-max_alloc","67108864"};
    int count=8;
    decoder_input(argv,&count,format);
    argv[count++]="-show_entries";
    argv[count++]="format=duration:stream=index,codec_type,codec_name,width,height,sample_rate,channels:stream_disposition=attached_pic";
    argv[count++]="-of"; argv[count++]="json"; argv[count++]="-i"; argv[count++]="fd:"; argv[count]=NULL;
    size_t out_len;
    unsigned char *out=decoder(input,argv,5,32u<<10,&out_len,err);
    if(!out) goto done;
    probe=json_loadb((const char *)out,out_len,JSON_REJECT_DUPLICATES,NULL);
    free(out);
    json_t *streams=json_object_get(probe,"streams"), *stream, *video=NULL, *audio=NULL;
    size_t i;
    json_array_foreach(streams,i,stream){
        const char *kind=safe_token(stream,"codec_type",codec_chars);
        if(!kind) continue;
        if(!video && !strcmp(kind,"video") && !lt_int(json_object_get(stream,"disposition"),"attached_pic",0)) video=stream;
        if(!audio && !strcmp(kind,"audio")) audio=stream;
    }
    if(!video && !audio){ *err="media contains no video or audio stream"; goto done; }

    long duration=duration_ms(probe),w=lt_int(video,"width",0),h=lt_int(video,"height",0);
    const char *vcodec=safe_token(video,"codec_name",codec_chars), *acodec=safe_token(audio,"codec_name",codec_chars);
    const char *rate=safe_token(audio,"sample_rate","0123456789");
    char duration_text[48]="unknown", video_text[128]="none", audio_text[128]="none", sampling[192]="";
    if(duration) snprintf(duration_text,sizeof(duration_text),"%ld ms",duration);
    if(video) snprintf(video_text,sizeof(video_text),"%s, %ldx%ld coded pixels",vcodec?vcodec:"unknown codec",w,h);
    if(audio) snprintf(audio_text,sizeof(audio_text),"%s, %s Hz, %ld channel(s)",acodec?acodec:"unknown codec",
                       rate?rate:"unknown",lt_int(audio,"channels",0));
    size_t offsets[13]={0};
    int samples=0;
    if(read_mode){
        if(duration && end>duration){ *err="end_ms exceeds the source duration"; goto done; }
        if(video){
            long index=lt_int(video,"index",-1);
            if(index<0 || index>=12 || w<1 || h<1 || w>8192 || h>8192 || w*h>16777216){
                *err="unsupported video stream dimensions or index"; goto done;
            }
            if(w>width){ h=h*width/w; w=width; if(h<1) h=1; }
            if(h>height){ w=w*height/h; h=height; if(w<1) w=1; }
            char seek[32],span[32],mapping[16],filter[160],frame_limit[32];
            snprintf(seek,sizeof(seek),"%ld.%03ld",start/1000,start%1000);
            snprintf(span,sizeof(span),"%ld.%03ld",(end-start)/1000,(end-start)%1000);
            snprintf(mapping,sizeof(mapping),"0:%ld",index);
            snprintf(filter,sizeof(filter),"trim=end=%s,fps=fps=%ld:round=up:eof_action=pass,scale=%ld:%ld,setsar=1",span,fps,w,h);
            snprintf(frame_limit,sizeof(frame_limit),"%ld",frames);
            char *const global[]={"/usr/bin/ffmpeg","-hide_banner","-v","error","-cpucount","1","-max_alloc","67108864",
                "-nostdin","-xerror","-filter_threads","1"};
            memcpy(argv,global,sizeof(global)); count=(int)(sizeof(global)/sizeof(*global));
            decoder_input(argv,&count,format);
            char *const render[]={"-noautorotate","-ss",seek,"-i","fd:","-map",mapping,"-t",span,"-an","-sn","-dn",
                "-vf",filter,"-frames:v",frame_limit,"-fps_mode","passthrough","-threads","1","-pix_fmt","yuvj444p",
                "-c:v","mjpeg","-q:v","5","-f","image2pipe","pipe:1",NULL};
            memcpy(argv+count,render,sizeof(render));
            jpeg=decoder(input,argv,10,JPEG_LIMIT,&out_len,err);
            if(!jpeg) goto done;
            size_t pos=0;
            while(pos<out_len){
                size_t len=jpeg_length(jpeg+pos,out_len-pos,w,h);
                if(!len || samples>=frames){ *err="media decoder returned invalid JPEG samples"; goto done; }
                pos+=len; offsets[++samples]=pos;
            }
        }
        snprintf(sampling,sizeof(sampling),"\nRequested interval: [%ld, %ld) ms. %d JPEG frame(s) sampled at %ld fps in order.%s",
                 start,end,samples,fps,video ? (samples ? "" : " No video frame decoded in the requested interval.") : " No video stream.");
    }
    if(asprintf(&result,"Sampled inspection of local media (%s, %zu bytes).\nDuration: %s\nVideo: %s\nAudio: %s%s",
                format,size,duration_text,video_text,audio_text,sampling)<0){
        result=NULL; *err="could not format media inspection result"; goto done;
    }
    for(int frame=0;frame<samples;frame++){
        if(lt_attach("image/jpeg",jpeg+offsets[frame],offsets[frame+1]-offsets[frame],err)){
            free(result); result=NULL; goto done;
        }
    }
    *err=NULL;
done:
    free(jpeg);
    json_decref(probe);
    if(input>=0) close(input);
    return result;
}
