"""群系与搜索：斑块占比、找首片、晶洞与水源的到达代价。"""

from __future__ import annotations

import math

from bingo_grading import gamedata, paths
from bingo_grading.mining import descend_cost, surface_y_for
from .model import FISH_WATER_BIOMES, Sourced, _biome_feature_blocks


def _patch_search_distance(area_fraction: float, patch_area: float) -> float:
    """到最近斑块/群系的期望距离：`½·√(平均斑块面积 ÷ 面积占比)`。

    把目标区域看成密度 `λ = 面积占比 ÷ 平均斑块面积`（片/格²）的二维泊松点过程，
    随机点到最近目标的期望距离是 `0.5/√λ`。`patch_area` 是密度的分母：
    - 找某个方块/水域时，用该目标自己的平均斑块面积；
    - 找某个群系时，用**本维度全部群系的平均斑块面积**（跨越其他群系的路程尺度），
      目标群系只用 `area_fraction` 决定要跨过多少个群系。
    """
    return 0.5 * math.sqrt(patch_area / area_fraction)


class BiomesMixin:
    def placed_by_biome_feature(self, block: str, *, pack: str | None = None) -> bool:
        """Whether a biome feature places this block. Only positive evidence of natural
        generation: tree decorators are not feature references. `False` when data is missing.
        """
        pack = pack or self.pack_version()
        worldgen = paths.worldgen_facts(pack)
        datapack = paths.datapack(pack)
        if not worldgen.exists or not datapack.exists:
            return False
        biome_dir = datapack.path / "minecraft" / "worldgen" / "biome"
        return block in _biome_feature_blocks(str(worldgen.path), str(biome_dir))

    def biome_spawn_weights(
        self, mob: str
    ) -> list[tuple[str, float, float, str]]:
        """群系刷怪表里出现在哪些群系：`[(群系, 权重, 同类别权重和, 类别)]`。

        只算 `biome:` 类 holder。用途同 `structure_spawn_weights()`：
        `w / W` 是「刷出来的是它」的机率，所以要拿一只平均要打死 `W / w` 只。

        **与结构不同的是「待多久」这一层没有数据**：结构里玩家是**在场**的，
        刷怪规则一直在跑；群系里玩家可能只是路过。这里的折中是把
        「等一只」当成固定周期（见 `gamedata.NATURAL_SPAWN_SECONDS`），
        并只统计**类别内**竞争——`monster` 与 `creature` 不共用刷怪名额。
        """
        mob_name = mob.split(":", 1)[-1]
        out: list[tuple[str, float, float, str]] = []
        for holder, rows in sorted(self._mob_spawn_index().items()):
            kind, _, biome = holder.partition(":")
            if kind != "biome" or not biome:
                continue
            target = None
            for entity, value in rows.items():
                if entity.split(":", 1)[-1] == mob_name:
                    target = value
                    break
            if target is None:
                continue
            weight = target.get("weight")
            if not isinstance(weight, (int, float)) or weight <= 0:
                continue
            category = str(target.get("category") or "")
            total = 0.0
            for value in rows.values():
                if str(value.get("category") or "") != category:
                    continue
                other = value.get("weight")
                if isinstance(other, (int, float)) and other > 0:
                    total += float(other)
            if total <= 0:
                continue
            out.append((biome, float(weight), total, category))
        return out


    def underground_biome_share(
        self, biome: str, *, dimension: str | None = None
    ) -> tuple[str, float] | None:
        """该群系是不是地下群系：`(所在维度, 占列比例)`。

        `spawn_distribution.underground_biome_weights` 来自 `biome-histogram`
        的地下层（每列一票：从浅到深找第一个与地表不同的群系）。地表群系在
        这一栏只是被掠过的列，比例 ≤ 0.02%；洞穴群系是 3.7%～18.6%。
        """
        best: tuple[str, float] | None = None
        for row in self.store.of_type("spawn_distribution"):
            if row.scope_level != "dimension":
                continue
            if dimension is not None and row.dimension != dimension:
                continue
            weights = row.value.get("underground_biome_weights")
            if not isinstance(weights, dict):
                continue
            share = weights.get(biome)
            if not isinstance(share, (int, float)):
                continue
            share = float(share)
            if share < gamedata.UNDERGROUND_BIOME_SHARE:
                continue
            if best is None or share > best[1]:
                best = (row.dimension, share)
        return best

    def _biome_mean_y(self, biome: str, dimension: str) -> float | None:
        """该群系体量的重心高度（`biome_profile.mean_y`）。"""
        for row in self.store.of("biome_profile", ""):
            if row.biome != biome or row.dimension != dimension:
                continue
            value = row.value.get("mean_y")
            if isinstance(value, (int, float)):
                return float(value)
        return None

    def _dimension_mean_patch_area(self, dimension: str) -> float | None:
        """本维度「平均群系斑块面积」（格²），是「跨越其他群系」的搜索尺度。

        派生自 `biome_patch`：每个斑块平均面积 = 总面积 ÷ 总斑块数。
        某群系斑块数 ∝ `area_fraction ÷ mean_area`，所以

            A_avg = 1 / Σ_b (area_fraction_b ÷ mean_area_b)

        实测主世界 ≈ 321 格²（55 个群系）、下界 ≈ 6827、末地 ≈ 956。
        """
        key = ("mean_patch", dimension)
        if key in self._dimension_cache:
            return self._dimension_cache[key]
        total = 0.0
        for row in self.store.of_type("biome_patch"):
            if row.scope_level != "biome" or row.dimension != dimension:
                continue
            value = row.value
            fraction = value.get("area_fraction")
            mean_area = value.get("mean_area")
            if (
                isinstance(fraction, (int, float))
                and isinstance(mean_area, (int, float))
                and fraction > 0
                and mean_area > 0
            ):
                total += float(fraction) / float(mean_area)
        result = 1.0 / total if total > 0 else None
        self._dimension_cache[key] = result
        return result

    def biome_search_cost(
        self,
        biome: str,
        *,
        dimension: str | None = None,
        include_descent: bool = True,
    ) -> tuple[Sourced, str] | None:
        """走到该群系的期望距离：`(Sourced 代价, 该群系所在维度)`。

        分两种群系：

        - **地表群系**：用 `biome_patch` 的**面积占比 + 本维度平均群系斑块面积**：
          `距离 ≈ ½·√(A_avg ÷ area_fraction)`。要算的是「跨越其他群系到达它」的
          路程，不是横穿目标群系内部的距离，所以尺度取本维度所有群系的平均斑块
          大小 `A_avg`（`_dimension_mean_patch_area`），目标群系只通过
          `area_fraction` 决定要跨过多少个群系。`mean_area` 缺失的旧快照退回
          「一个区块一片」的 256 格² 假设。
        - **地下群系**（`underground_biome_weights` 显著，如 lush_caves /
          dripstone_caves / deep_dark）：`biome_patch` 量到的是它在**地表**的
          那点露头（lush_caves 仅 0.003% 面积），不能当搜索面用。二维改用
          `biome-histogram` 的地下占列比例（每列一票，从浅到深找第一个与
          地表不同的群系）算水平距离，尺度同样用本维度平均群系斑块面积；三维
          则是**打洞/下潜**到该群系的体量重心（`biome_profile.mean_y`），按
          竖井口径 `descend_cost` 计价。`include_descent=False` 只算水平段——
          `mining()` 的 `estimate` 已经自己含了从地表挖到矿段的竖井，不能再收一次。
        """
        underground = self.underground_biome_share(biome, dimension=dimension)
        if underground is not None:
            found_dimension, share = underground
            scale = self._dimension_mean_patch_area(found_dimension)
            if scale is None:
                scale = 256.0
            distance = _patch_search_distance(share, scale)
            run = self.travel(distance, underground=False)
            total = run.value
            detail = (
                f"走到 {biome.split(':')[-1]} 下方（{distance:.0f} 格；"
                f"地下占列 {share:.1%}，本维度平均群系斑块 {scale:.0f} 格²）"
            )
            source = "spawn_distribution:underground"
            if include_descent:
                mean_y = self._biome_mean_y(biome, found_dimension)
                if mean_y is None:
                    detail += "（缺群系纵段数据，未计打洞）"
                else:
                    top = surface_y_for(found_dimension)
                    depth = max(0.0, float(top) - mean_y)
                    if depth > 0:
                        shaft = descend_cost(depth, surface_y=top)
                        total += shaft
                        detail += (
                            f" + 打洞到 y{mean_y:.0f}（自 y{top} 下潜 "
                            f"{depth:.0f} 格，{shaft:.2f} TU）"
                        )
                        source += "+biome_profile:depth"
            return Sourced(total, source, detail), found_dimension

        best: tuple[float, str, float] | None = None
        for row in self.store.of_type("biome_patch"):
            if row.biome != biome:
                continue
            if dimension is not None and row.dimension != dimension:
                continue
            fraction = row.value.get("area_fraction")
            if not isinstance(fraction, (int, float)) or fraction <= 0:
                continue
            scale = self._dimension_mean_patch_area(row.dimension)
            if scale is None:
                fallback = row.value.get("mean_area")
                scale = (
                    float(fallback)
                    if isinstance(fallback, (int, float)) and fallback > 0
                    else 256.0
                )
            distance = _patch_search_distance(float(fraction), float(scale))
            if best is None or distance < best[0]:
                best = (distance, row.dimension, float(scale))
        if best is None:
            return None
        distance, found_dimension, scale = best
        underground_dim = found_dimension != "minecraft:overworld"
        travel = self.travel(distance, underground=underground_dim)
        detail = (
            f"走到 {biome.split(':')[-1]}（{distance:.0f} 格；"
            f"本维度平均群系斑块 {scale:.0f} 格²）"
        )
        return Sourced(travel.value, "biome_patch:search", detail), found_dimension


    def pale_garden_heart_reach(self) -> tuple[Sourced, str] | None:
        """走到一处 creaking_heart 的代价：先到苍白之园，再在群系里找有心的树。

        heart 只长在苍白之园的 pale oak 树顶（10% 的树带心），所以不能拿全图
        散点密度直接算——那会把「先找到群系」这一段漏掉。群系内密度按
        `heart 全图密度 ÷ 群系面积占比` 反推，两个数都来自快照。
        """
        biome = self.biome_search_cost("minecraft:pale_garden")
        if biome is None:
            return None
        fraction = None
        for row in self.store.of_type("biome_patch"):
            if row.biome != "minecraft:pale_garden":
                continue
            value = row.value.get("area_fraction")
            if isinstance(value, (int, float)) and value > 0:
                fraction = float(value)
                break
        density = None
        for row in self.store.of("block_density", "minecraft:creaking_heart"):
            # 只取全图行：群系级行是另一次扫描的口径，两者不能混用。
            if row.biome:
                continue
            value = row.value.get("per_chunk_density")
            if isinstance(value, (int, float)) and value > 0:
                density = float(value)
                break
        if fraction is None or density is None:
            return None
        inside = density / fraction
        distance = 0.5 * math.sqrt(256.0 / inside)
        walk = self.travel(distance, underground=False)
        detail = (
            f"{biome[1]}，再在群系里找带心的树 {distance:.0f} 格"
            f"（heart 全图 {density:.4f}/区块 ÷ 群系占比 {fraction:.4%} = {inside:.3f}/区块）"
        )
        return Sourced(biome[0].value + walk.value, "biome_patch+block_density", detail), detail


    def _derive_biome_specific(
        self,
        stat_type: str,
        *,
        dimension: str,
        min_samples: int,
        min_blocks: int = 0,
        single_is_specific: bool = False,
    ) -> frozenset[str]:
        """按群系密度离散度派生「群系特异」主体（矿石与非矿石共用）。

        判据：最富群系的每等效区块密度 ÷ 各群系中位数 ≥
        `gamedata.BIOME_SPECIFIC_ORE_RATIO`（2.5）。`reliable is False` 的群系行
        可能是覆盖区块不足的噪声，必须先排除；非矿石行还会丢掉数到的方块数
        不足 `MIN_DENSITY_BLOCKS` 的零星噪声行。
        """
        densities: dict[str, list[float]] = {}
        for subject, blocks, equivalent in self.store.biome_samples(stat_type, dimension):
            if min_blocks and blocks < min_blocks:
                continue
            densities.setdefault(subject, []).append(float(blocks) / float(equivalent))
        derived: set[str] = set()
        for subject, values in densities.items():
            if len(values) == 1:
                if single_is_specific:
                    derived.add(subject)
                continue
            if len(values) < min_samples:
                continue
            values.sort()
            if len(values) == 2:
                # 两个点时中位数退化为较大值，改看富群系相对贫群系的倍数。
                if values[0] > 0 and values[-1] / values[0] >= gamedata.BIOME_SPECIFIC_ORE_RATIO:
                    derived.add(subject)
                continue
            median = values[len(values) // 2]
            if median > 0 and values[-1] / median >= gamedata.BIOME_SPECIFIC_ORE_RATIO:
                derived.add(subject)
        return frozenset(derived)

    def biome_specific_ores(self, *, dimension: str | None = None) -> frozenset[str]:
        """现场派生「真按群系过滤生成」的矿石集合（`ore_density`）。

        实测正好选出 copper / gold / emerald / deepslate_emerald 四种，与手写集合
        一致。数据缺失或样本不足时退回 `gamedata.BIOME_SPECIFIC_ORES`——那个集合
        是 2026-11 实测后手写的，留作兜底而不是唯一来源。
        """
        dimension = dimension or self.dimension
        key = ("biome_specific_ores", dimension)
        cached = self._dimension_cache.get(key)
        if cached is not None:
            return cached
        derived = self._derive_biome_specific(
            "ore_density", dimension=dimension, min_samples=5
        )
        result = derived if derived else gamedata.BIOME_SPECIFIC_ORES
        self._dimension_cache[key] = result
        return result

    def biome_specific_blocks(self, *, dimension: str | None = None) -> frozenset[str]:
        """现场派生「群系特产」非矿石方块（`block_density` 群系行）。

        与矿石同一判据（最富群系 ÷ 中位 ≥ 2.5）；木头的不同树种、沙、陶瓦、
        紫颂类都靠它进入「专门去某群系挖」的候选。群系级行只统计
        `total_blocks >= MIN_DENSITY_BLOCKS` 的可靠样本，否则零星几块的噪声
        会把普通方块（石头、泥土）抬成假特产。
        """
        dimension = dimension or self.dimension
        key = ("biome_specific_blocks", dimension)
        cached = self._dimension_cache.get(key)
        if cached is not None:
            return cached
        result = self._derive_biome_specific(
            "block_density",
            dimension=dimension,
            min_samples=2,
            min_blocks=gamedata.MIN_DENSITY_BLOCKS,
            single_is_specific=True,
        )
        self._dimension_cache[key] = result
        return result

    def block_search_cost(
        self, block: str, *, dimension: str | None = None
    ) -> tuple[Sourced, str] | None:
        """走到最近一处该方块的期望距离：`(Sourced 代价, 说明)`。

        与 `water_search_cost` 同一套面积占比法：`距离 ≈ ½·√(256 ÷ 每区块个数)`。
        取 0.5 是因为「最近的斑块」通常在半个网格内。

        用于「看得见但稀有」的方块——蜂巢（森林 0.0048/区块，约每 208 区块一个，
        折算 115 格）就属于这类：不用挖穿岩层，但要专门去找。
        """
        dimension = dimension or self.dimension
        rows = [
            row
            for row in self.store.of("block_density", block)
            if row.dimension == dimension
        ]
        # 「到最近的这个方块」用维度级密度（全图平均）；群系级行是「去那个群系
        # 能挖到多少」，两种口径不能混，否则会拿最富群系当全图密度。
        scoped = [row for row in rows if not row.biome] or rows
        density = 0.0
        for row in scoped:
            value = row.value.get("per_chunk_density")
            if isinstance(value, (int, float)) and value > density:
                density = float(value)
        if density <= 0:
            return None
        distance = 0.5 * math.sqrt(256.0 / density)
        found = self.travel(distance, underground=False)
        detail = (
            f"走到最近的 {block.split(':')[-1]}（{distance:.0f} 格；"
            f"每区块 {density:.4f} 个）"
        )
        return Sourced(found.value, "block_density:search", detail), detail


    def geode_harvest(
        self, *, entries_per_cluster: float = 4.0, dimension: str | None = None
    ) -> tuple[Sourced, str] | None:
        """一次紫水晶洞的收获：`(碎片数, 说明)`。

        `mine_vein` 那套「挖穿岩层、平均挖 1/ρ 块才碰到一块目标」对紫水晶是错的：
        洞是个球形空腔，挖到任意一块洞壁就意味着整窝都在手边。所以按「挖到第一块
        洞壁 → 采走这一窝」算，孔数靠实测密度：

            每洞成熟簇 = (cluster 密度 ÷ budding 密度) × `GEODE_BUDDING`

        两个密度都来自快照（`block_density`），只有 `GEODE_BUDDING` 是结构常量。
        实测 cluster 0.0539、budding 1.2616 → 每 23 块 budding 才有一颗长成，
        乘 30 得 **1.28 簇/洞**，按每簇 4 个碎片算是 **5.1 个碎片/洞**。

        芽挖掉不掉碎片（只有成熟簇掉），所以小/中/大芽不计收益。
        """
        dimension = dimension or self.dimension
        counts: dict[str, float] = {}
        for subject in ("minecraft:amethyst_cluster", "minecraft:budding_amethyst"):
            rows = [
                row
                for row in self.store.of("block_density", subject)
                if row.dimension == dimension
            ]
            # 洞内比例用维度级总量（全图平均），群系级行是另一个口径。
            for row in [row for row in rows if not row.biome] or rows:
                density = row.value.get("per_chunk_density")
                if isinstance(density, (int, float)) and density > 0:
                    counts[subject] = float(density)
                    break
        cluster = counts.get("minecraft:amethyst_cluster")
        budding = counts.get("minecraft:budding_amethyst")
        if not cluster or not budding:
            return None
        ratio = cluster / budding
        clusters = ratio * gamedata.GEODE_BUDDING
        shards = clusters * entries_per_cluster
        detail = (
            f"每洞 {gamedata.GEODE_BUDDING:g} 块 budding × "
            f"成熟簇占比 {ratio:.2%}（{cluster:.4f}/{budding:.4f}）= "
            f"{clusters:.2f} 簇 × {entries_per_cluster:g} 个碎片 = {shards:.2f} 个/洞"
        )
        return Sourced(shards, "block_density:geode", detail), detail


    def water_search_cost(
        self, biomes: object = None
    ) -> tuple[Sourced, str] | None:
        """走到最近一处水域的期望距离：`(Sourced 代价, 用了哪个群系)`。

        用 `biome_patch` 的**面积占比**估：`到最近斑块的期望距离 ≈ ½·√(A_avg ÷ 面积占比)`。
        与 `biome_search_cost` 同口径：尺度取本维度全部群系的平均斑块面积
        `A_avg`（跨群系路程），不再用目标水域群系自己的 `mean_area`——
        否则同一个目标群系会因自身斑块碎/大而被判得远/近。

        `biomes` 传入该生物自带的栖息地（来源索引的 `biomes` 字段），只在这些群系里找：
        鲑鱼能在河里捞（15 格），河豚只能在暖/温海洋（110 格），差异很实在。
        不传就取所有水域群里最近的那个。

        为什么需要它：抓鱼（`code/mob_buckets`）、取水、钓鱼都要「有水的地方」，
        而鱼类没有 `mob_density`（C17 撤回后不再采生物密度），
        不另给一个「找水」的成本，鱼桶就只能靠「跟渔夫买」。

        这是**估计值**：只保证量级（十几格到两百格），不保证精度。
        """
        wanted = {
            biome if biome.startswith("minecraft:") else f"minecraft:{biome}"
            for biome in (biomes or ())
            if isinstance(biome, str)
        }
        allowed = FISH_WATER_BIOMES & wanted if wanted else FISH_WATER_BIOMES
        best: tuple[float, str, float, float] | None = None
        for row in self.store.of_type("biome_patch"):
            if row.biome not in allowed:
                continue
            fraction = row.value.get("area_fraction")
            area = row.value.get("mean_area")
            if not isinstance(fraction, (int, float)) or fraction <= 0:
                continue
            if not isinstance(area, (int, float)) or area <= 0:
                continue
            scale = self._dimension_mean_patch_area(row.dimension)
            if scale is None:
                scale = float(area) if area > 0 else 256.0
            distance = _patch_search_distance(float(fraction), float(scale))
            if best is None or distance < best[0]:
                best = (distance, row.biome, float(fraction), float(scale))
        if best is None:
            return None
        distance, biome, fraction, scale = best
        found = self.travel(distance, underground=False)
        detail = (
            f"走到最近水域（{biome.split(':')[-1]}，"
            f"{distance:.0f} 格；该类群系占 {fraction * 100:.1f}% 面积、"
            f"本维度平均群系斑块 {scale:.0f} 格²）"
        )
        return Sourced(found.value, "biome_patch:water_search", detail), biome
