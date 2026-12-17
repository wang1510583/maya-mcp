// Motion Studio / read only skeleton metadata and selected world transforms.
// No user paths, plug-ins, textures or external files. Binary stdin/stdout.
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#ifdef _WIN32
#include <io.h>
#include <fcntl.h>
#endif
#include "ufbx.h"

static void need(bool ok, const char *why) {
    if (!ok) { std::fprintf(stderr, "%s\n", why); std::exit(2); }
}
template <typename T> static T input() {
    T v;
    need(std::fread(&v, sizeof(v), 1, stdin) == 1, "TRUNCATED");
    return v;
}
static void quoted(ufbx_string str) {
    std::putchar('"');
    need(str.length <= 4096, "NAME");
    for (size_t i=0; i<str.length; i++) {
        unsigned char c = (unsigned char)str.data[i];
        if (c == '"' || c == '\\') std::putchar('\\');
        if (c < 32) std::putchar(' ');
        else std::putchar(c);
    }
    std::putchar('"');
}
static void pose(const ufbx_matrix &m, bool binary) {
    const auto t=ufbx_matrix_to_transform(&m);
    auto p=t.translation; auto q=t.rotation; auto s=t.scale;
    const double a[]={p.x,p.y,p.z,q.x,q.y,q.z,q.w,s.x,s.y,s.z};
    float row[10];
    for (int i=0; i<10; i++) {
        need(std::isfinite(a[i]) && std::abs(a[i])<1e12, "NONFINITE");
        if (!binary) std::printf("%c%.14g", i==0?'[':',', a[i]);
        else row[i]=(float)a[i];
    }
    if (binary) need(std::fwrite(row,sizeof(row),1,stdout)==1,"WRITE");
    else std::putchar(']');
}
static void describe(ufbx_scene *s) {
    size_t count = s->nodes.count;
    need(s->anim_stacks.count<=128, "TAKES");
    std::vector<const ufbx_matrix *> bind(count, nullptr);
    for (auto cluster : s->skin_clusters) {
        if (cluster->bone_node) bind[cluster->bone_node->typed_id]=&cluster->bind_to_world;
    }
    for (auto p:s->poses) {
        if (!p->is_bind_pose) continue;
        for (auto &bp:p->bone_poses)
            if (bp.bone_node) bind[bp.bone_node->typed_id]=&bp.bone_to_world;
    }
    // Some skeleton-only exports have an animated default transform but
    // encode their joint axes in PreRotation/PostRotation. Offer the user
    // this alternative without destroying pivots or the original curves.
    std::vector<ufbx_prop_override_desc> zeros;
    for (auto n:s->nodes) if (n->bone) {
        ufbx_prop_override_desc over={};
        over.element_id=n->element_id;
        over.prop_name={UFBX_Lcl_Rotation, std::strlen(UFBX_Lcl_Rotation)};
        zeros.push_back(over);
    }
    ufbx_anim_opts neutral_opts={};
    neutral_opts.prop_overrides={zeros.data(),zeros.size()};
    neutral_opts.result_allocator.memory_limit=32*1024*1024;
    auto *neutral=ufbx_create_anim(s,&neutral_opts,nullptr);
    ufbx_evaluate_opts eval={};
    eval.temp_allocator.memory_limit=128*1024*1024;
    eval.result_allocator.memory_limit=128*1024*1024;
    auto *zero=neutral?ufbx_evaluate_scene(s,neutral,0,&eval,nullptr):nullptr;
    std::printf("{\"fps\":%.12g,\"version\":%u,\"ascii\":%s,\"nodes\":[",
        s->settings.frames_per_second, s->metadata.version, s->metadata.ascii ? "true":"false");
    for (auto n:s->nodes) {
        if (n->typed_id) std::putchar(',');
        std::printf("{\"parent\":%d,\"joint\":%s,\"name\":",n->parent?(int)n->parent->typed_id:-1,n->bone?"true":"false");
        quoted(n->name); std::printf(",\"rest\":"); pose(n->node_to_world,false);
        if (bind[n->typed_id]) {
            std::printf(",\"bind\":"); pose(*bind[n->typed_id],false);
        }
        if (zero) {
            std::printf(",\"zero\":"); pose(zero->nodes.data[n->typed_id]->node_to_world,false);
        }
        std::putchar('}');
    }
    if(zero) ufbx_free_scene(zero);
    if(neutral) ufbx_free_anim(neutral);
    std::printf("],\"takes\":[");
    size_t total=0;
    for (size_t index=0; index<std::max<size_t>(1,s->anim_stacks.count); index++) {
        if (index) std::putchar(',');
        auto stack = s->anim_stacks.count ? s->anim_stacks.data[index]:nullptr;
        auto anim = stack ? stack->anim:s->anim;
        std::printf("{\"name\":");if (stack) quoted(stack->name);else std::printf("\"Take\"");
        std::printf(",\"curves\":[");
        bool first=true;
        std::vector<unsigned char> active(count);
        if (anim) for(auto layer:anim->layers) {
            for(auto &prop:layer->anim_props) {
                auto node=ufbx_as_node(prop.element);
                if (!node || !prop.anim_value) continue;
                const char *k=prop.prop_name.data;
                int attr=std::strcmp(k,UFBX_Lcl_Translation)==0?0:std::strcmp(k,UFBX_Lcl_Rotation)==0?3:std::strcmp(k,UFBX_Lcl_Scaling)==0?6:-1;
                if (attr<0) continue;
                for(int i=0;i<3;i++) {
                    auto *curve=prop.anim_value->curves[i];
                    if (!curve || !curve->keyframes.count) continue;
                    total+=curve->keyframes.count;
                    need(total<=2500000, "KEYS");
                    if (!first) std::putchar(',');
                    first=false;
                    std::printf("[%u,%d,[",node->typed_id,attr+i);
                    size_t j=0;
                    for(auto &f:curve->keyframes) {
                        need(std::isfinite(f.time) && std::abs(f.time)<1e8, "TIME");
                        need(std::isfinite(f.value), "NONFINITE");
                        if(j++)std::putchar(',');
                        std::printf("%.15g",f.time);
                    }
                    std::printf("],[");
                    bool sep=false;
                    for (j=0;j+1<curve->keyframes.count;j++) {
                        auto &f=curve->keyframes.data[j];
                        auto &g=curve->keyframes.data[j+1];
                        if (f.value!=g.value || (f.interpolation==UFBX_INTERPOLATION_CUBIC &&
                                                 (f.right.dy!=0 || g.left.dy!=0)))
                            active[node->typed_id]=1;
                        if (f.interpolation!=UFBX_INTERPOLATION_CONSTANT_PREV && f.interpolation!=UFBX_INTERPOLATION_CONSTANT_NEXT) continue;
                        if (f.value==curve->keyframes.data[j+1].value) continue;
                        if(sep) std::putchar(',');
                        std::printf("%d",(int)(j+1)*(f.interpolation==UFBX_INTERPOLATION_CONSTANT_PREV?1:-1));
                        sep=true;
                    }
                    std::printf("]]");
                }
            }
        }
        std::printf("],\"active\":[");
        first=true;
        for (size_t i=0;i<active.size();i++) if (active[i]) {
            std::printf("%s%u",first?"":",",(unsigned)i);
            first=false;
        }
        std::printf("]}");
    }
    std::printf("]}");
}

int main() {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    uint32_t size=input<uint32_t>(), take=input<uint32_t>();
    need(size>0 && size<=64u*1024*1024,"LENGTH");
    std::vector<char> bytes(size);
    need(std::fread(bytes.data(),1,size,stdin)==size, "TRUNCATED");
    ufbx_load_opts opts={};
    opts.file_format=UFBX_FILE_FORMAT_FBX;
    opts.ignore_geometry=true;
    opts.skip_skin_vertices=true;
    opts.ignore_embedded=true;
    opts.load_external_files=false;
    opts.node_depth_limit=256;
    opts.temp_allocator.memory_limit=256*1024*1024;
    opts.result_allocator.memory_limit=320*1024*1024;
    opts.target_axes=ufbx_axes_right_handed_y_up;
    opts.target_unit_meters=0.01;
    opts.space_conversion=UFBX_SPACE_CONVERSION_MODIFY_GEOMETRY;
    ufbx_error error={};
    auto *s=ufbx_load_memory(bytes.data(),size,&opts,&error);
    need(s!=nullptr,"FORMAT");
    need(s->nodes.count<=8192,"NODES");
    if(take==UINT32_MAX) {
        describe(s);
    } else {
        need(take<std::max<size_t>(1,s->anim_stacks.count),"TAKE");
        auto anim=s->anim_stacks.count?s->anim_stacks.data[take]->anim:s->anim;
        auto num=input<uint32_t>(), times=input<uint32_t>();
        need(num>0 && num<=1024 && times>0 && times<=100000 && (uint64_t)num*times<=5000000, "SIZE");
        std::vector<uint32_t> ids(num);
        for(auto &id:ids) { id=input<uint32_t>();need(id<s->nodes.count,"INDEX"); }
        ufbx_evaluate_opts ev={};
        ev.temp_allocator.memory_limit=128*1024*1024;
        ev.result_allocator.memory_limit=128*1024*1024;
        for (uint32_t i=0;i<times;i++) {
            double t=input<double>();
            need(std::isfinite(t) && std::abs(t)<1e8,"TIME");
            ufbx_scene *frame=ufbx_evaluate_scene(s,anim,t,&ev,&error);
            need(frame!=nullptr,"EVALUATE");
            for (auto id:ids)pose(frame->nodes.data[id]->node_to_world,true);
            ufbx_free_scene(frame);
        }
    }
    ufbx_free_scene(s);
    return 0;
}
