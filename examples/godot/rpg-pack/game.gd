# A small dungeon made only from the files the asset pipeline published into res://pack.
# Arrow keys or WASD move, space attacks. Two hits bring an enemy down.
# "-- --check" loads everything, plays each animation and prints a report. "-- --demo" plays by itself.
extends Node2D

const PACK := "res://pack/"
const HEROES := ["guild-knight", "moor-raider", "rune-mage"]
const ITEMS := ["iron-sword", "guard-shield", "war-axe", "rune-staff"]
const SPEED := 150.0
const SIDES := {
	"N": TileSet.CELL_NEIGHBOR_TOP_SIDE, "NE": TileSet.CELL_NEIGHBOR_TOP_RIGHT_CORNER,
	"E": TileSet.CELL_NEIGHBOR_RIGHT_SIDE, "SE": TileSet.CELL_NEIGHBOR_BOTTOM_RIGHT_CORNER,
	"S": TileSet.CELL_NEIGHBOR_BOTTOM_SIDE, "SW": TileSet.CELL_NEIGHBOR_BOTTOM_LEFT_CORNER,
	"W": TileSet.CELL_NEIGHBOR_LEFT_SIDE, "NW": TileSet.CELL_NEIGHBOR_TOP_LEFT_CORNER,
}
const STEPS := {"S": Vector2.DOWN, "N": Vector2.UP, "W": Vector2.LEFT, "E": Vector2.RIGHT}


class Fighter:
	var sprite := AnimatedSprite2D.new()
	var clip := "idle"
	var facing := "S"
	var health := 2
	var busy := false
	var beat := 0.0
	var home := Vector2.ZERO

	func play(name: String) -> void:
		clip = name
		sprite.play("%s_%s" % [name, facing])


var floor_cells := {}
var tile := Vector2.ONE
var level: Dictionary
var fighters: Array[Fighter] = []
var knight: Fighter
var burst: SpriteFrames
var torches: Array[PointLight2D] = []
var demo := false
var clock := 0.0


func read(path: String) -> Dictionary:
	return JSON.parse_string(FileAccess.get_file_as_string(PACK + path))


func texture(path: String) -> Texture2D:
	return ImageTexture.create_from_image(Image.load_from_file(ProjectSettings.globalize_path(PACK + path)))


func _ready() -> void:
	demo = "--demo" in OS.get_cmdline_user_args()
	RenderingServer.set_default_clear_color(Color("1b1e29"))
	level = read("moor-dungeon/level.json")
	burst = flipbook("rune-burst/effect/effect")
	build_floor()
	y_sort_enabled = true
	var starts := places()
	for index in HEROES.size():
		fighters.append(spawn(HEROES[index], starts[index]))
	knight = fighters[0]
	var camera := Camera2D.new()
	camera.position_smoothing_enabled = true
	camera.zoom = Vector2(1.5, 1.5)
	camera.offset = Vector2(0, -30)
	knight.sprite.add_child(camera)
	build_lights()
	build_items()
	if "--check" in OS.get_cmdline_user_args():
		report()


# --- the level

func build_floor() -> void:
	for room in level["rooms"]:
		var rect: Array = room["rect"]
		for x in range(rect[0], rect[0] + rect[2]):
			for y in range(rect[1], rect[1] + rect[3]):
				floor_cells[flip(x, y)] = true
	for connection in level["connections"]:
		for cell in connection["cells"]:
			floor_cells[flip(cell[0], cell[1])] = true
	var data := read("moor-dungeon/tiles/dungeon.json")
	tile = Vector2(data["tile"][0], data["tile"][1])
	var layer := TileMapLayer.new()
	layer.tile_set = tileset(data, texture("moor-dungeon/tiles/dungeon.png"))
	layer.z_index = -1
	add_child(layer)
	var around: Array[Vector2i] = []
	for x in range(-8, int(level["size"][0]) + 8):
		for y in range(-8, int(level["size"][1]) + 8):
			around.append(Vector2i(x, y))
	layer.set_cells_terrain_connect(around, 0, 0, false)
	var ground: Array[Vector2i] = []
	ground.assign(floor_cells.keys())
	layer.set_cells_terrain_connect(ground, 0, 1, false)


# Blender counts rows upward and Godot downward.
func flip(x: int, y: int) -> Vector2i:
	return Vector2i(x, int(level["size"][1]) - 1 - y)


func tileset(data: Dictionary, atlas: Texture2D) -> TileSet:
	var tiles := TileSet.new()
	tiles.tile_size = Vector2i(tile)
	tiles.add_terrain_set()
	tiles.set_terrain_set_mode(0, TileSet.TERRAIN_MODE_MATCH_CORNERS_AND_SIDES)
	var names := []
	for terrain in data["terrains"]:
		names.append(terrain["id"])
		tiles.add_terrain(0)
	var source := TileSetAtlasSource.new()
	source.texture = atlas
	source.texture_region_size = Vector2i(tile)
	source.margins = Vector2i.ONE * int(data["layout"]["margin"])
	source.separation = Vector2i.ONE * int(data["layout"]["separation"])
	tiles.add_source(source, 0)
	for entry in data["tiles"]:
		var cell := Vector2i(entry["cell"][0], entry["cell"][1])
		source.create_tile(cell)
		var info := source.get_tile_data(cell, 0)
		info.terrain_set = 0
		info.terrain = names.find(entry["terrain"])
		for side in data["mask_bits"]:
			var same: bool = entry["mask"] == null or side in entry["neighbours"]
			info.set_terrain_peering_bit(SIDES[side], info.terrain if same else 0)
	return tiles


# Torches in the corners of every room, and a dim lantern on the knight.
func build_lights() -> void:
	var dusk := CanvasModulate.new()
	dusk.color = Color(0.46, 0.47, 0.62)
	add_child(dusk)
	for room in level["rooms"]:
		var rect: Array = room["rect"]
		var corner := Vector2(flip(rect[0], rect[1] + rect[3] - 1)) * tile
		var size := Vector2(rect[2], rect[3]) * tile
		for spot in [Vector2(30, 30), Vector2(size.x - 30, 30), Vector2(30, size.y - 30), size - Vector2(30, 30)]:
			var torch := lamp(Color(1.0, 0.55, 0.2), 1.5, 2.6)
			torch.position = corner + spot
			add_child(torch)
			torches.append(torch)
	knight.sprite.add_child(lamp(Color(1.0, 0.85, 0.65), 0.8, 3.4))


func lamp(color: Color, energy: float, reach: float) -> PointLight2D:
	var fade := Gradient.new()
	fade.colors = PackedColorArray([Color.WHITE, Color(0.35, 0.35, 0.35), Color.BLACK])
	fade.offsets = PackedFloat32Array([0.0, 0.4, 1.0])
	var glow := GradientTexture2D.new()
	glow.gradient = fade
	glow.fill = GradientTexture2D.FILL_RADIAL
	glow.fill_from = Vector2(0.5, 0.5)
	glow.fill_to = Vector2(1.0, 0.5)
	glow.width = 128
	glow.height = 128
	var light := PointLight2D.new()
	light.texture = glow
	light.texture_scale = reach
	light.color = color
	light.energy = energy
	return light


# The knight stands in the start room, the others beside each other in the nearest large one.
func places() -> Array[Vector2]:
	var best: Array = level["rooms"][0]["rect"]
	for room in level["rooms"]:
		if room["rect"][2] * room["rect"][3] > best[2] * best[3]:
			best = room["rect"]
	var middle := (Vector2(flip(best[0], best[1] + best[3] - 1)) + Vector2(best[2], best[3]) / 2) * tile
	return [middle + Vector2(-60, 20), middle + Vector2(tile.x, -30), middle + Vector2(0, tile.y)]


# --- the characters

func spawn(id: String, where: Vector2) -> Fighter:
	var data := read(id + "/atlas/hero.json")
	var fighter := Fighter.new()
	var frame: Dictionary = data["clips"][0]["directions"][0]["frames"][0]
	fighter.sprite.name = id
	fighter.sprite.sprite_frames = frames(data, texture(id + "/atlas/hero.png"))
	fighter.sprite.centered = false
	fighter.sprite.offset = -Vector2(frame["pivot"][0] + frame["offset"][0], frame["pivot"][1] + frame["offset"][1])
	fighter.sprite.position = where
	fighter.home = where
	fighter.sprite.animation_finished.connect(finished.bind(fighter))
	add_child(fighter.sprite)
	fighter.play("idle")
	return fighter


func frames(data: Dictionary, atlas: Texture2D) -> SpriteFrames:
	var result := SpriteFrames.new()
	result.remove_animation("default")
	for clip in data["clips"]:
		for direction in clip["directions"]:
			var animation := "%s_%s" % [clip["name"], direction["name"]]
			result.add_animation(animation)
			result.set_animation_speed(animation, clip["fps"])
			result.set_animation_loop(animation, clip["name"] in ["idle", "walk"])
			for frame in direction["frames"]:
				var part := AtlasTexture.new()
				part.atlas = atlas
				part.region = Rect2(frame["rect"][0], frame["rect"][1], frame["rect"][2], frame["rect"][3])
				part.margin = Rect2(
					frame["offset"][0], frame["offset"][1],
					frame["source_size"][0] - frame["rect"][2], frame["source_size"][1] - frame["rect"][3]
				)
				result.add_frame(animation, part)
	return result


func finished(fighter: Fighter) -> void:
	if fighter.clip == "attack":
		strike(fighter)
		fighter.busy = false
		fighter.play("idle")


func strike(attacker: Fighter) -> void:
	for other in fighters:
		var gap := other.sprite.position - attacker.sprite.position
		if other == attacker or other.health <= 0 or gap.length() > 85 or gap.dot(STEPS[attacker.facing]) < 0:
			continue
		if attacker != knight and other != knight:
			continue
		other.health -= 1 if other != knight else 0
		flash(other.sprite.position + Vector2(0, -38))
		other.sprite.modulate = Color(1.6, 0.6, 0.6)
		create_tween().tween_property(other.sprite, "modulate", Color.WHITE, 0.3)
		if other.health <= 0:
			other.busy = true
			other.play("death")


func flipbook(path: String) -> SpriteFrames:
	var data := read(path + ".json")
	var atlas := texture(path + ".png")
	var result := SpriteFrames.new()
	result.set_animation_speed("default", data["fps"] * 2)
	result.set_animation_loop("default", false)
	for frame in data["frames"]:
		var part := AtlasTexture.new()
		part.atlas = atlas
		part.region = Rect2(frame["rect"][0], frame["rect"][1], frame["rect"][2], frame["rect"][3])
		result.add_frame("default", part)
	return result


# One turn of the spell effect, bright in the dark and fading out.
func flash(where: Vector2) -> void:
	var effect := AnimatedSprite2D.new()
	effect.sprite_frames = burst
	effect.position = where
	effect.z_index = 1
	effect.scale = Vector2(0.5, 0.5)
	effect.material = CanvasItemMaterial.new()
	effect.material.blend_mode = CanvasItemMaterial.BLEND_MODE_ADD
	effect.material.light_mode = CanvasItemMaterial.LIGHT_MODE_UNSHADED
	var glow := lamp(Color(0.3, 1.0, 0.85), 1.6, 1.6)
	effect.add_child(glow)
	add_child(effect)
	effect.play()
	var fade := create_tween().set_parallel()
	fade.tween_property(effect, "scale", Vector2(1.1, 1.1), 0.33)
	fade.tween_property(effect, "modulate:a", 0.0, 0.18).set_delay(0.15)
	fade.tween_property(glow, "energy", 0.0, 0.33)
	effect.animation_finished.connect(effect.queue_free)


func act(fighter: Fighter, direction: Vector2, attack: bool, delta: float) -> void:
	if fighter.busy:
		return
	if direction != Vector2.ZERO:
		fighter.facing = ("E" if direction.x > 0 else "W") if absf(direction.x) > absf(direction.y) else ("S" if direction.y > 0 else "N")
	if attack:
		fighter.busy = true
		fighter.play("attack")
		return
	for axis in [Vector2(direction.x, 0), Vector2(0, direction.y)]:
		var target: Vector2 = fighter.sprite.position + axis * SPEED * delta
		if open(target):
			fighter.sprite.position = target
	fighter.play("walk" if direction != Vector2.ZERO else "idle")


func open(point: Vector2) -> bool:
	for corner in [Vector2(-16, -8), Vector2(16, -8), Vector2(-16, 8), Vector2(16, 8)]:
		if not floor_cells.has(Vector2i(((point + corner) / tile).floor())):
			return false
	return true


func _process(delta: float) -> void:
	clock += delta
	for index in torches.size():
		torches[index].energy = 1.5 + 0.18 * sin(clock * 9.0 + index * 2.1) + 0.1 * sin(clock * 23.0 + index)
	for fighter in fighters.slice(1):
		think(fighter, delta)
	if demo:
		play_alone(delta)
		return
	var wish := Vector2(
		Input.get_axis("ui_left", "ui_right") + float(Input.is_key_pressed(KEY_D)) - float(Input.is_key_pressed(KEY_A)),
		Input.get_axis("ui_up", "ui_down") + float(Input.is_key_pressed(KEY_S)) - float(Input.is_key_pressed(KEY_W))
	)
	act(knight, wish.limit_length(1), Input.is_key_pressed(KEY_SPACE), delta)


func think(enemy: Fighter, delta: float) -> void:
	if enemy.health <= 0:
		return
	enemy.beat -= delta
	var gap := knight.sprite.position - enemy.sprite.position
	if gap.length() < 75:
		var swing := enemy.beat <= 0 and not enemy.busy
		if swing:
			enemy.beat = 2.2
		act(enemy, gap.normalized() * 0.01 if swing else Vector2.ZERO, swing, delta)
		return
	var turn := fmod(clock * 0.35 + enemy.home.x, 2.0) < 1.0
	var goal := enemy.home + Vector2(45 if turn else -45, 0)
	var way := goal - enemy.sprite.position
	act(enemy, way.normalized() * 0.5 if way.length() > 4 else Vector2.ZERO, false, delta)


func play_alone(delta: float) -> void:
	var target: Fighter = null
	for enemy in fighters.slice(1):
		if enemy.health > 0:
			target = enemy
			break
	if target == null or clock < 0.6:
		act(knight, Vector2.ZERO, false, delta)
		return
	# Come up beside the enemy, not in front of or behind it, so the swing shows.
	var side := -1.0 if knight.sprite.position.x < target.sprite.position.x else 1.0
	var way := target.sprite.position + Vector2(58 * side, 2) - knight.sprite.position
	if way.length() > 5:
		act(knight, way.normalized(), false, delta)
	else:
		knight.beat -= delta
		var swing := knight.beat <= 0
		if swing and not knight.busy:
			knight.beat = 0.25
		act(knight, Vector2(-side * 0.01, 0), swing, delta)


# --- items and the check

func build_items() -> void:
	var overlay := CanvasLayer.new()
	add_child(overlay)
	for index in ITEMS.size():
		var icon := TextureRect.new()
		icon.texture = texture(ITEMS[index] + "/icon/item_Item_64.png")
		icon.position = Vector2(960 / 2.0 - 146 + index * 74, 540 - 80)
		overlay.add_child(icon)


func report() -> void:
	var found := {"characters": {}, "floor_cells": floor_cells.size(), "items": ITEMS.size()}
	flash(knight.sprite.position)
	found["effect_frames"] = burst.get_frame_count("default")
	for fighter in fighters:
		var sheet := fighter.sprite.sprite_frames
		var played := 0
		for animation in sheet.get_animation_names():
			fighter.sprite.play(animation)
			await get_tree().process_frame
			played += int(fighter.sprite.is_playing() and sheet.get_frame_count(animation) > 1)
		found["characters"][fighter.sprite.name] = {"animations": sheet.get_animation_names().size(), "played": played}
	print("PACK_REPORT:" + JSON.stringify(found))
	get_tree().quit()
