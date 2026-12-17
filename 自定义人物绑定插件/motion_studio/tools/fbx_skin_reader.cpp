// Standalone, bounded, read-only character importer. No file names or external assets.
// Input: uint32 + FBX bytes. Output: little endian binary consumed by fbx_skin.py.
#include "ufbx.h"
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <vector>
#ifdef _WIN32
#include <io.h>
#include <fcntl.h>
#endif

static void require(bool ok, const char *reason) {
    if (!ok) { std::fprintf(stderr, "%s\n", reason); std::exit(2); }
}
static void emit(const void *data, size_t size) {
    static size_t total = 0;
    total += size;
    require(total <= 96u * 1024 * 1024, "OUTPUT_SIZE");
    if (size) require(std::fwrite(data, 1, size, stdout) == size, "WRITE");
}
static void number(uint32_t x) { emit(&x, sizeof(x)); }
static void text(ufbx_string name) {
    require(name.length <= 4096, "NAME");
    number((uint32_t)name.length);
    emit(name.data, name.length);
}
static float scalar(double value) {
    require(std::isfinite(value) && std::abs(value) < 1e8, "INVALID");
    return (float)value;
}
static void transform(const ufbx_matrix &mat) {
    auto t = ufbx_matrix_to_transform(&mat);
    auto p = t.translation; auto q = t.rotation; auto s = t.scale;
    double row[] = {p.x,p.y,p.z, q.x,q.y,q.z,q.w, s.x,s.y,s.z};
    for (double value : row) scalar(value);
    emit(row, sizeof(row));
}
static bool invertible(const ufbx_matrix &mat) {
    return std::abs(ufbx_matrix_determinant(&mat)) > 1e-18;
}
static void skeleton(ufbx_scene *scene) {
    const size_t count = scene->nodes.count;
    number((uint32_t)count);
    std::vector<const ufbx_matrix *> bind(count);
    for (auto pose : scene->poses) if (pose->is_bind_pose) {
        for (auto &bone : pose->bone_poses) if (bone.bone_node && invertible(bone.bone_to_world)) {
            bind[bone.bone_node->typed_id] = &bone.bone_to_world;
        }
    }
    // Prefer cluster bind transforms over animated defaults or a stale pose object.
    std::vector<double> importance(count, -1.);
    for (auto cluster : scene->skin_clusters) {
        if (!cluster->bone_node || !invertible(cluster->bind_to_world)) continue;
        // Skins exported separately can register a different bind for one joint.
        // Use the strongest evidence, not whichever accessory was exported last.
        uint32_t id = cluster->bone_node->typed_id;
        double influence = 0.;
        for (double w : cluster->weights) if (w > 0.) influence += w;
        if (influence > importance[id]) {
            bind[id] = &cluster->bind_to_world;
            importance[id] = influence;
        }
    }
    std::vector<ufbx_matrix> world(count);
    for (auto node : scene->nodes) {
        uint32_t id = node->typed_id;
        auto parent = node->parent;
        require(!parent || parent->typed_id < id, "PARENT");
        number(parent ? parent->typed_id : UFBX_NO_INDEX);
        number(node->bone ? 1 : 0);
        text(node->name);
        transform(node->node_to_world);
        if (bind[id]) {
            world[id] = *bind[id];
        } else if (parent && invertible(parent->node_to_world)) {
            auto inv = ufbx_matrix_invert(&parent->node_to_world);
            auto local = ufbx_matrix_mul(&inv, &node->node_to_world);
            world[id] = ufbx_matrix_mul(&world[parent->typed_id], &local);
        } else {
            world[id] = node->node_to_world;
        }
        transform(world[id]);
    }
}
struct Vertex { float data[16]; };
static_assert(sizeof(Vertex) == 64, "Unexpected vertex padding");

static void mesh_data(ufbx_mesh *mesh, const ufbx_node *node) {
    auto skin = mesh->skin_deformers.data[0];
    require(skin->clusters.count && skin->clusters.count <= 2048, "SKIN");
    require(mesh->num_vertices <= skin->vertices.count && mesh->num_indices == mesh->vertex_indices.count, "SKIN");
    require(node->materials.count <= 512, "MESH_MATERIALS");
    require(mesh->max_face_triangles <= 16384, "POLYGON");
    auto first = skin->clusters.data[0];
    // Geometry -> bone -> bind world. A mesh's current node matrix can
    // carry animation or additional geometric offsets and is not its bind.
    auto geo = ufbx_matrix_mul(&first->bind_to_world, &first->geometry_to_bone);
    if (!invertible(geo)) geo = node->geometry_to_world;
    require(invertible(geo), "MATRIX");
    auto reverse = ufbx_matrix_invert(&geo);
    auto normal = ufbx_matrix_for_normals(&geo);
    number(node->typed_id);
    number(node->visible);
    number((uint32_t)mesh->num_vertices);
    number((uint32_t)skin->clusters.count);
    for (auto c : skin->clusters) {
        require(c->bone_node != nullptr, "SKIN");
        number(c->bone_node->typed_id);
    }
    for (auto c : skin->clusters) {
        // Three.js expects column major 4x4 inverse matrices. Preserve
        // the cluster's geometry transform even if different skins disagree.
        auto inv = ufbx_matrix_mul(&c->geometry_to_bone, &reverse);
        float values[16] = {};
        for (int j=0; j<4; ++j) for (int i=0; i<3; ++i)
            values[j*4+i] = scalar(inv.v[j*3+i]);
        values[15] = 1.f;
        emit(values, sizeof(values));
    }

    uint32_t flags = 0;
    if (skin->skinning_method == UFBX_SKINNING_METHOD_DUAL_QUATERNION ||
        skin->skinning_method == UFBX_SKINNING_METHOD_BLENDED_DQ_LINEAR) flags |= 1;
    if (mesh->skin_deformers.count > 1) flags |= 2;
    std::vector<Vertex> corners(mesh->num_indices);
    for (size_t i = 0; i < mesh->num_indices; i++) {
        auto vi = mesh->vertex_indices.data[i];
        require(vi < mesh->vertices.count && vi < skin->vertices.count, "INDEX");
        auto pt = ufbx_transform_position(&geo, mesh->vertices.data[vi]);
        ufbx_vec3 n = {};
        if (mesh->vertex_normal.exists)
            n = ufbx_transform_direction(&normal, ufbx_get_vertex_vec3(&mesh->vertex_normal, i));
        double mag = std::sqrt(n.x*n.x + n.y*n.y + n.z*n.z);
        if (!std::isfinite(mag) || mag < 1e-12 || mag > 1e12) {
            // Some FBX writers leave uninitialized normals on a few faces.
            // Repair only those corners; avoid changing valid smoothing seams.
            auto face_id = ufbx_find_face_index(mesh, (uint32_t)i);
            require(face_id < mesh->faces.count, "INDEX");
            auto fallback = ufbx_get_weighted_face_normal(&mesh->vertex_position, mesh->faces.data[face_id]);
            n = ufbx_transform_direction(&normal, fallback);
            mag = std::sqrt(n.x*n.x + n.y*n.y + n.z*n.z);
            if (!std::isfinite(mag) || mag < 1e-14) { n = {0,1,0}; mag=1; }
            flags |= 16;
        }
        ufbx_vec2 uv = {};
        if (mesh->vertex_uv.exists) uv = ufbx_get_vertex_vec2(&mesh->vertex_uv, i);
        Vertex vertex = {{scalar(pt.x),scalar(pt.y),scalar(pt.z),scalar(n.x/mag),scalar(n.y/mag),
                          scalar(n.z/mag),scalar(uv.x),scalar(uv.y)}};
        auto v = skin->vertices.data[vi];
        double sum = 0;
        auto count = std::min<uint32_t>(v.num_weights, 4u);
        require((size_t)v.weight_begin + count <= skin->weights.count, "SKIN");
        for (uint32_t j = 0; j < count; j++) {
            auto w = skin->weights.data[v.weight_begin+j];
            require(w.cluster_index < skin->clusters.count && std::isfinite(w.weight), "SKIN");
            vertex.data[8+j] = (float)w.cluster_index;
            vertex.data[12+j] = scalar(std::max<double>(0,w.weight));
            sum += vertex.data[12+j];
        }
        if (sum < 1e-12) { vertex.data[12]=1; sum=1; flags |= 4; }
        if (v.num_weights > 4 && sum < 0.999) flags |= 8;
        for (uint32_t j=0; j<4; j++) vertex.data[12+j] /= (float)sum;
        corners[i] = vertex;
    }
    std::vector<uint32_t> remap(mesh->num_indices);
    ufbx_vertex_stream stream = {corners.data(), corners.size(), sizeof(Vertex)};
    ufbx_allocator_opts scratch = {};
    scratch.memory_limit = 128u * 1024 * 1024;
    size_t count = ufbx_generate_indices(&stream, 1, remap.data(), remap.size(), &scratch, nullptr);
    require(count > 0 && count <= corners.size(), "PACK");
    number(flags);
    number((uint32_t)count);
    emit(corners.data(), count * sizeof(Vertex));

    // Keep all per-corner attributes when triangulating n-gons and splitting materials.
    std::vector<uint32_t> tris(mesh->max_face_triangles * 3);
    std::vector<std::vector<uint32_t>> groups(node->materials.count + 1);
    for (size_t f = 0; f < mesh->num_faces; f++) {
        auto face = mesh->faces.data[f];
        if (face.num_indices < 3 || (f < mesh->face_hole.count && mesh->face_hole.data[f])) continue;
        uint32_t n = ufbx_triangulate_face(tris.data(), tris.size(), mesh, face);
        auto mi = f < mesh->face_material.count ? mesh->face_material.data[f] : 0u;
        auto &ids = groups[std::min<size_t>(mi, node->materials.count)];
        for (size_t j = 0; j < (size_t)n*3; j++) {
            auto corner = tris[j];
            require(corner < remap.size(), "INDEX");
            ids.push_back(remap[corner]);
        }
    }
    size_t group_count = 0;
    for (auto &group : groups) if (group.size()) group_count++;
    number((uint32_t)group_count);
    for (size_t i=0; i<groups.size(); i++) {
        auto &ids = groups[i];
        if (!ids.size()) continue;
        auto mat = i < node->materials.count ? node->materials.data[i] : nullptr;
        ufbx_vec3 c = {0.5,0.5,0.5};
        if (mat) {
            if (mat->pbr.base_color.has_value) c = mat->pbr.base_color.value_vec3;
            else if (mat->fbx.diffuse_color.has_value) c = mat->fbx.diffuse_color.value_vec3;
        }
        number(mat ? mat->typed_id : UFBX_NO_INDEX);
        text(mat ? mat->name : ufbx_string{});
        float rgb[] = {scalar(c.x),scalar(c.y),scalar(c.z)};
        emit(rgb, sizeof(rgb));
        number((uint32_t)ids.size());
        emit(ids.data(), ids.size()*sizeof(uint32_t));
    }
}

// Export references and blobs only. No path received from an FBX is opened.
static uint32_t file_id(const ufbx_scene *s, const ufbx_texture *t) {
    return t->has_file ? t->file_index : (uint32_t)s->texture_files.count + t->typed_id;
}

static void textures(const ufbx_scene *s) {
    require(s->materials.count <= 4096 && s->textures.count <= 4096 &&
            s->texture_files.count <= 2048, "MATERIALS");
    size_t files = s->texture_files.count;
    for (auto tex : s->textures) if (!tex->has_file && tex->content.size) files++;
    require(files <= 2048, "TEXTURES");
    number((uint32_t)files);
    size_t bytes = 0;
    auto file = [&](uint32_t id, ufbx_string relative, ufbx_string absolute, ufbx_blob content) {
        number(id);
        text(relative);
        text(absolute);
        bytes += content.size;
        require(bytes <= 64u * 1024 * 1024, "TEXTURE_SIZE");
        number((uint32_t)content.size);
        emit(content.data, content.size);
    };
    for (auto &entry : s->texture_files)
        file(entry.index, entry.relative_filename, entry.absolute_filename, entry.content);
    for (auto tex : s->textures) {
        if (!tex->has_file && tex->content.size)
            file(file_id(s, tex), tex->name, {}, tex->content);
    }

    number((uint32_t)s->materials.count);
    size_t total_links = 0;
    struct Link {
        uint32_t id, priority;
        ufbx_string prop, shader;
    };
    for (auto mat : s->materials) {
        number(mat->typed_id);
        std::vector<Link> links;
        auto append = [&](const ufbx_texture *tex, uint32_t priority, ufbx_string prop, ufbx_string shader) {
            if (!tex) return;
            // Layered textures may contain a stack of ordinary file textures.
            // The top layer is the best preview candidate when no baked image is present.
            for (size_t j = tex->file_textures.count; j > 0; j--) {
                auto item = tex->file_textures.data[j-1];
                require(++total_links <= 16384, "LINKS");
                if (item->has_file || item->content.size)
                    links.push_back({file_id(s, item), priority, prop, shader});
            }
        };
        append(mat->pbr.base_color.texture, 2, {}, {});
        append(mat->fbx.diffuse_color.texture, 1, {}, {});
        for (auto &entry : mat->textures)
            append(entry.texture, 0, entry.material_prop, entry.shader_prop);
        number((uint32_t)links.size());
        for (auto &link : links) {
            number(link.id);
            number(link.priority);
            text(link.prop);
            text(link.shader);
        }
    }
}

int main() {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    uint32_t size;
    require(std::fread(&size, sizeof(size), 1, stdin) == 1 && size && size <= 64u*1024*1024, "SIZE");
    std::vector<char> raw(size);
    require(std::fread(raw.data(), 1, size, stdin) == size, "INPUT");
    ufbx_load_opts opts = {};
    opts.file_format = UFBX_FILE_FORMAT_FBX;
    opts.ignore_animation = true;
    opts.ignore_embedded = false;
    opts.load_external_files = false;
    opts.generate_missing_normals = true;
    opts.node_depth_limit = 256;
    opts.temp_allocator.memory_limit = 256u * 1024 * 1024;
    opts.result_allocator.memory_limit = 320u * 1024 * 1024;
    opts.target_axes = ufbx_axes_right_handed_y_up;
    opts.target_unit_meters = 0.01;
    opts.space_conversion = UFBX_SPACE_CONVERSION_MODIFY_GEOMETRY;
    ufbx_error error = {};
    auto scene = ufbx_load_memory(raw.data(), size, &opts, &error);
    require(scene != nullptr, "FORMAT");
    require(scene->nodes.count <= 8192, "NODES");
    // A model may consist of hundreds of small skinned accessories.
    // Budget the actual preview meshes and their aggregate geometry.
    constexpr size_t max_skin_meshes = 1024; // actor_cache.MAX_SKIN_MESHES
    size_t indices=0, triangles=0;
    std::vector<ufbx_mesh *> meshes;
    for (auto mesh : scene->meshes) {
        if (!mesh->skin_deformers.count || !mesh->instances.count || !mesh->num_triangles) continue;
        indices += mesh->num_indices;
        triangles += mesh->num_triangles;
        require(meshes.size() < max_skin_meshes, "MESH_COUNT");
        require(indices <= 4000000, "CORNERS");
        require(triangles <= 1600000, "TRIANGLES");
        meshes.push_back(mesh);
    }
    require(!meshes.empty(), "NO_SKIN");
    emit("SKN2", 4);
    skeleton(scene);
    number((uint32_t)meshes.size());
    for (auto mesh : meshes) mesh_data(mesh, mesh->instances.data[0]);
    textures(scene);
    ufbx_free_scene(scene);
    return 0;
}
