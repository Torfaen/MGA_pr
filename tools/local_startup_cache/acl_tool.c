/* Android Bionic staging helper. The only mutable objects are in our own staging tree. */
extern int open(const char *, int, ...);
extern int close(int);
extern int mkdir(const char *, unsigned int);
extern int rmdir(const char *);
extern int getuid(void);
extern char *getcwd(char *, unsigned long);
extern int *__errno(void);
extern long syscall(long, ...);
extern long fgetxattr(int, const char *, void *, unsigned long);
extern int fsetxattr(int, const char *, const void *, unsigned long, int);
extern int strcmp(const char *, const char *);
extern int strncmp(const char *, const char *, unsigned long);
extern unsigned long strlen(const char *);
extern int snprintf(char *, unsigned long, const char *, ...);
extern int printf(const char *, ...);
extern int fflush(void *);
extern void _exit(int);

static const char master[] =
    "/storage/emulated/0/Android/data/com.bandainamcoent.gget_WW/files/master_data";
typedef struct { unsigned short tag, permission; unsigned int id; } entry;
typedef struct { unsigned int version; entry entries[5]; } acl;

static acl permissions(int owner, int game) {
    acl result = {2, {{1,owner,~0U}, {2,game,10049}, {4,0,~0U},
                      {16,game,~0U}, {32,0,~0U}}};
    return result;
}

static int check_acl(int fd, const char *key, const acl *desired) {
    acl actual = {0};
    if (fgetxattr(fd,key,&actual,sizeof actual) != sizeof actual ||
        actual.version != desired->version) return 1;
    for (int i=0;i<5;i++) {
        const entry *a=&actual.entries[i], *b=&desired->entries[i];
        if (a->tag!=b->tag || a->permission!=b->permission || a->id!=b->id) return 1;
    }
    return 0;
}

static int set_and_check(int fd, const char *key, const acl *desired) {
    return fsetxattr(fd,key,desired,sizeof *desired,0) || check_acl(fd,key,desired);
}
static int alnum(char c) {
    return (c>='a'&&c<='z') || (c>='A'&&c<='Z') || (c>='0'&&c<='9');
}

static int staging_cwd(void) {
    char cwd[512], prefix[512];
    int n=snprintf(prefix,sizeof prefix,"%s/.mga-lang-restore-",master);
    if (!getcwd(cwd,sizeof cwd) || strncmp(prefix,cwd,n) || strlen(cwd)!=n+8) return 0;
    for (int i=n;i<n+8;i++) if (!alnum(cwd[i])) return 0;
    return 1;
}

static int safe_relative(const char *rel) {
    if (!strcmp(rel,"language_tables") || !strcmp(rel,"language_catalogs")) return 1;
    if (strncmp(rel,"language_tables/",16) && strncmp(rel,"language_catalogs/",18)) return 0;
    if (strlen(rel)>350) return 0;
    for (int i=0;rel[i];i++) {
        char c=rel[i];
        if (!(alnum(c) || c=='_' || c=='-' || c=='/' || c=='.')) return 0;
        if (c=='/' && (!rel[i+1] || rel[i+1]=='/' || rel[i+1]=='.')) return 0;
    }
    return 1;
}

static int move_new(const char *from, const char *to) {
    return syscall(276,-100,from,-100,to,1);
}

/* Linux requires write access to a moved directory when changing its "..".
   Reparent our own directory under a hidden sibling first. Seal that inode
   through its open fd, then do the final rename within the destination parent. */
static int publish_directory(const char *from, const char *hidden, const char *final) {
    int fd=open(from,0);
    if (fd<0) return 74;
    acl temporary=permissions(7,7), sealed=permissions(5,7);
    if (set_and_check(fd,"system.posix_acl_access",&temporary)) {close(fd);return 75;}
    if (move_new(from,hidden)) {
        int e=*__errno(); close(fd); *__errno()=e; return 74;
    }
    if (!set_and_check(fd,"system.posix_acl_access",&sealed) && !move_new(hidden,final)) {
        close(fd); return 0;
    }
    int e=*__errno();
    /* Both hidden and from designate this run's staging names, never the live target. */
    if (set_and_check(fd,"system.posix_acl_access",&temporary) || move_new(hidden,from)) {
        printf("staged directory rollback failed errno=%d\n",*__errno()); close(fd);return 76;
    }
    close(fd); *__errno()=e; return 74;
}

static int probe(void) {
    const char *prefix="/storage/emulated/0/Android/data/com.bandainamcoent.gget_WW/files/mga-language-acl-";
    char cwd[512];
    unsigned long l=strlen(prefix);
    if (!getcwd(cwd,sizeof cwd) || strncmp(cwd,prefix,l) || strlen(cwd)!=l+8) return 82;
    for (int i=0;i<8;i++) if (!alnum(cwd[l+i])) return 82;
    if (mkdir("src",0700) || mkdir("dst",0700) || mkdir("src/from",0700) || mkdir("dst/taken",0700)) return 83;
    int fd=open("src/from",0);
    acl access=permissions(5,7), inherited=permissions(7,7);
    int rc=0;
    if (fd<0 || set_and_check(fd,"system.posix_acl_default",&inherited) ||
        set_and_check(fd,"system.posix_acl_access",&access)) rc=85;
    if (fd>=0) close(fd);
    if (!rc) {
        int result=move_new("src/from","dst/original");
        printf("direct sealed cross-parent rename rc=%d errno=%d\n",result,result?*__errno():0);
        if (!result) {
            fd=open("dst/original",0);
            acl writable=permissions(7,7);
            if (fd<0 || set_and_check(fd,"system.posix_acl_access",&writable) ||
                move_new("dst/original","src/from")) rc=89;
            if (fd>=0) close(fd);
        }
    }
    if (!rc && (publish_directory("src/from","dst/hidden","dst/taken")!=74 || *__errno()!=17)) rc=86;
    if (!rc && publish_directory("src/from","dst/hidden","dst/ready")) rc=87;
    if (rmdir(rc?"src/from":"dst/ready") || rmdir("dst/taken") || rmdir("dst") || rmdir("src")) return 88;
    if (!rc) printf("cross-parent sealed publication and EEXIST rollback: ok\n");
    return rc;
}

static int operate(int argc, char **argv) {
    if (argc==2 && getuid()==2000 && !strcmp(argv[1],"probe")) return probe();
    if (argc!=3 || getuid()!=2000 || !staging_cwd() || !safe_relative(argv[2])) return 64;
    const char *mode=argv[1], *rel=argv[2];
    if (!strcmp(mode,"check-live-dir") || !strcmp(mode,"check-live-file")) {
        char destination[1024];
        snprintf(destination,sizeof destination,"%s/%s",master,rel);
        int fd=open(destination,0), dir=!strcmp(mode,"check-live-dir");
        if (fd<0) return 66;
        acl access=permissions(dir?5:4,dir?7:6), inherited=permissions(7,7);
        int bad=check_acl(fd,"system.posix_acl_access",&access) ||
                (dir && check_acl(fd,"system.posix_acl_default",&inherited));
        close(fd); return bad?77:0;
    }
    if (!strcmp(mode,"publish-file") || !strcmp(mode,"publish-dir")) {
        char destination[1024], sibling[1024], cwd[512];
        snprintf(destination,sizeof destination,"%s/%s",master,rel);
        if (!strcmp(mode,"publish-file")) return move_new(rel,destination)==0 ? 0 : 74;
        if (!getcwd(cwd,sizeof cwd)) return 64;
        unsigned long slash=strlen(destination);
        while (slash>0 && destination[slash-1]!='/') slash--;
        snprintf(sibling,sizeof sibling,"%.*s.mga-lang-incoming-%s",(int)slash,destination,cwd+strlen(cwd)-8);
        return publish_directory(rel,sibling,destination);
    }
    int dir=!strcmp(mode,"seal-dir");
    if (!dir && strcmp(mode,"seal-file")) return 65;
    int fd=open(rel,0);
    if (fd<0) return 66;
    /* The shell owns staged files. Only the named game UID gets write access. */
    acl access=permissions(dir?5:4,dir?7:6);
    acl inherited=permissions(7,7);
    int bad=dir && set_and_check(fd,"system.posix_acl_default",&inherited);
    if (!bad) bad=set_and_check(fd,"system.posix_acl_access",&access);
    close(fd);
    return bad ? 67 : 0;
}

__attribute__((used,noreturn)) void acl_entry(unsigned long *initial) {
    int rc=operate((int)initial[0],(char **)(initial+1));
    if (rc) printf("acl/publish rc=%d errno=%d\n",rc,*__errno());
    fflush(0); _exit(rc); __builtin_unreachable();
}
__asm__(".text\n.global _start\n.type _start,%function\n_start:\nmov x0, sp\nb acl_entry\n");
