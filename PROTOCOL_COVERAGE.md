# Protocol coverage inventory

Minecraft 26.1, protocol 775.

Registered wire codecs: 117 / 257 packet table entries.

**This is not a vanilla completeness percentage.** A codec, an ACK-only response and a full game behavior are different things.

Behavior statuses are declared scope; only the corresponding tests establish their tested scenarios.

| State | Direction | ID | Packet | Codec | Status | Behavior / limits |
| --- | --- | --- | --- | --- | --- | --- |
| handshake | serverbound | 0x00 | set_protocol | Handshake | transport | Handshake state routing |
| handshake | serverbound | 0xfe | legacy_server_list_ping | — | unimplemented |  |
| status | serverbound | 0x00 | ping_start | StatusRequest | transport | Status response / ping-pong |
| status | serverbound | 0x01 | ping | PingRequest | transport | Status response / ping-pong |
| status | clientbound | 0x00 | server_info | StatusResponse | transport | Status response / ping-pong |
| status | clientbound | 0x01 | ping | PongResponse | transport | Status response / ping-pong |
| login | serverbound | 0x00 | login_start | LoginStart | partial | Offline login / configuration transition; Online authentication and encryption are absent |
| login | serverbound | 0x01 | encryption_begin | — | unimplemented |  |
| login | serverbound | 0x02 | login_plugin_response | LoginPluginResponse | codec_only |  |
| login | serverbound | 0x03 | login_acknowledged | LoginAcknowledged | partial | Offline login / configuration transition; Online authentication and encryption are absent |
| login | serverbound | 0x04 | cookie_response | — | unimplemented |  |
| login | clientbound | 0x00 | disconnect | LoginDisconnect | transport | Offline login framing and negotiation |
| login | clientbound | 0x01 | encryption_begin | — | unimplemented |  |
| login | clientbound | 0x02 | success | LoginSuccess | transport | Offline login framing and negotiation |
| login | clientbound | 0x03 | compress | SetCompression | transport | Offline login framing and negotiation |
| login | clientbound | 0x04 | login_plugin_request | — | unimplemented |  |
| login | clientbound | 0x05 | cookie_request | — | unimplemented |  |
| configuration | serverbound | 0x00 | settings | ConfigClientInformation | transport | Client settings, brand and play transition |
| configuration | serverbound | 0x01 | cookie_response | — | unimplemented |  |
| configuration | serverbound | 0x02 | custom_payload | ConfigPluginMessage | transport | Client settings, brand and play transition |
| configuration | serverbound | 0x03 | finish_configuration | ConfigFinishAck | transport | Client settings, brand and play transition |
| configuration | serverbound | 0x04 | keep_alive | ConfigKeepAliveResponse | ignored | Decoded and intentionally ignored |
| configuration | serverbound | 0x05 | pong | ConfigPong | ignored | Decoded and intentionally ignored |
| configuration | serverbound | 0x06 | resource_pack_receive | — | unimplemented |  |
| configuration | serverbound | 0x07 | select_known_packs | — | unimplemented |  |
| configuration | serverbound | 0x08 | custom_click_action | — | unimplemented |  |
| configuration | serverbound | 0x09 | accept_code_of_conduct | — | unimplemented |  |
| configuration | clientbound | 0x00 | cookie_request | — | unimplemented |  |
| configuration | clientbound | 0x01 | custom_payload | ConfigSendPluginMessage | transport | Configuration, registries/tags and disconnect |
| configuration | clientbound | 0x02 | disconnect | ConfigDisconnect | transport | Configuration, registries/tags and disconnect |
| configuration | clientbound | 0x03 | finish_configuration | ConfigFinish | transport | Configuration, registries/tags and disconnect |
| configuration | clientbound | 0x04 | keep_alive | ConfigKeepAlive | codec_only |  |
| configuration | clientbound | 0x05 | ping | — | unimplemented |  |
| configuration | clientbound | 0x06 | reset_chat | — | unimplemented |  |
| configuration | clientbound | 0x07 | registry_data | RegistryData | transport | Configuration, registries/tags and disconnect |
| configuration | clientbound | 0x08 | remove_resource_pack | — | unimplemented |  |
| configuration | clientbound | 0x09 | add_resource_pack | — | unimplemented |  |
| configuration | clientbound | 0x0a | store_cookie | — | unimplemented |  |
| configuration | clientbound | 0x0b | transfer | — | unimplemented |  |
| configuration | clientbound | 0x0c | feature_flags | FeatureFlags | transport | Configuration, registries/tags and disconnect |
| configuration | clientbound | 0x0d | tags | UpdateTags | transport | Configuration, registries/tags and disconnect |
| configuration | clientbound | 0x0e | select_known_packs | — | unimplemented |  |
| configuration | clientbound | 0x0f | custom_report_details | — | unimplemented |  |
| configuration | clientbound | 0x10 | server_links | — | unimplemented |  |
| configuration | clientbound | 0x11 | clear_dialog | — | unimplemented |  |
| configuration | clientbound | 0x12 | show_dialog | — | unimplemented |  |
| configuration | clientbound | 0x13 | code_of_conduct | — | unimplemented |  |
| play | serverbound | 0x00 | teleport_confirm | ConfirmTeleportation | transport | Play position/rotation, view, teleport and keep-alive transport; Movement physics/anti-cheat are not implemented |
| play | serverbound | 0x01 | attack | Attack | partial | Optional player/application living-entity melee, charge, critical/sprint/sweep, common enchantments and armor/shield guards; optional zombie and default farm-animal death loot with bounded item/XP delivery; Full mob equipment, species-specific defenses, smash/special weapons and general native living simulation remain open |
| play | serverbound | 0x02 | query_block_nbt | — | unimplemented |  |
| play | serverbound | 0x03 | select_bundle_item | — | unimplemented |  |
| play | serverbound | 0x04 | set_difficulty | — | unimplemented |  |
| play | serverbound | 0x05 | change_gamemode | — | unimplemented |  |
| play | serverbound | 0x06 | message_acknowledgement | — | unimplemented |  |
| play | serverbound | 0x07 | chat_command | ChatCommand | partial | ChatModule / application events; Unsigned/system chat; no Brigadier command tree |
| play | serverbound | 0x08 | chat_command_signed | — | unimplemented |  |
| play | serverbound | 0x09 | chat_message | ChatMessage | partial | ChatModule / application events; Unsigned/system chat; no Brigadier command tree |
| play | serverbound | 0x0a | chat_session_update | — | unimplemented |  |
| play | serverbound | 0x0b | chunk_batch_received | ChunkBatchReceived | transport | Play position/rotation, view, teleport and keep-alive transport; Movement physics/anti-cheat are not implemented |
| play | serverbound | 0x0c | client_command | ClientCommand | partial | Optional VitalsModule handles action 0 (same-instance respawn). Optional StatisticsModule handles action 1 (request_stats). Action 2 (request_gamerule_values) is decoded. |
| play | serverbound | 0x0d | tick_end | ClientTickEnd | partial | Player motion tracks client tick boundaries for movement inherited by projectiles; Optional player motion policy |
| play | serverbound | 0x0e | settings | PlayClientInformation | transport | Play position/rotation, view, teleport and keep-alive transport; Movement physics/anti-cheat are not implemented |
| play | serverbound | 0x0f | tab_complete | — | unimplemented |  |
| play | serverbound | 0x10 | configuration_acknowledged | PlayConfigurationAcknowledged | ignored | Decoded; no game simulation / reconfiguration behavior |
| play | serverbound | 0x11 | enchant_item | — | unimplemented |  |
| play | serverbound | 0x12 | window_click | ContainerClick | partial | Canonical player/container/crafting and optional furnace slot transactions; shared source/window guards and state resync; Full components, special crafting and trade screens absent; throws require item service |
| play | serverbound | 0x13 | close_window | CloseContainer | partial | Scoped screen closing, cursor return and optional crafting input custody/merge/drop retry; Pending return is bounded and session-local; no persistence |
| play | serverbound | 0x14 | set_slot_state | — | unimplemented |  |
| play | serverbound | 0x15 | cookie_response | — | unimplemented |  |
| play | serverbound | 0x16 | custom_payload | PlayPluginMessage | ignored | Raw payload decoded; no channel implementation |
| play | serverbound | 0x17 | debug_subscription_request | — | unimplemented |  |
| play | serverbound | 0x18 | edit_book | — | unimplemented |  |
| play | serverbound | 0x19 | query_entity_nbt | — | unimplemented |  |
| play | serverbound | 0x1a | use_entity | EntityInteract | partial | Optional living-entity right-click event with hand, native lpVec3 point and sneaking. Spawn-egg offspring and breeding can inherit farm models and sheep wool color. Other policies cover feeding, cow milk, default mooshroom stew, sheep shearing and two-handed dyeing; Other creature-specific feeding, taming, trading and mount actions remain open |
| play | serverbound | 0x1b | generate_structure | — | unimplemented |  |
| play | serverbound | 0x1c | keep_alive | KeepAliveResponse | transport | Play position/rotation, view, teleport and keep-alive transport; Movement physics/anti-cheat are not implemented |
| play | serverbound | 0x1d | lock_difficulty | — | unimplemented |  |
| play | serverbound | 0x1e | position | SetPlayerPosition | partial | Optional swept block collision, true support, native common landing surfaces, Jump Boost safe distance and cancellable landing damage; teleport ACK gates motion; No full native speed/gravity/flight/pose/travel; block side effects, fluid height and generic attribute system remain incomplete |
| play | serverbound | 0x1f | position_look | SetPlayerPositionAndRotation | partial | Optional swept block collision, true support, native common landing surfaces, Jump Boost safe distance and cancellable landing damage; teleport ACK gates motion; No full native speed/gravity/flight/pose/travel; block side effects, fluid height and generic attribute system remain incomplete |
| play | serverbound | 0x20 | look | SetPlayerRotation | partial | Optional swept block collision, true support, native common landing surfaces, Jump Boost safe distance and cancellable landing damage; teleport ACK gates motion; No full native speed/gravity/flight/pose/travel; block side effects, fluid height and generic attribute system remain incomplete |
| play | serverbound | 0x21 | flying | SetPlayerOnGround | partial | Optional swept block collision, true support, native common landing surfaces, Jump Boost safe distance and cancellable landing damage; teleport ACK gates motion; No full native speed/gravity/flight/pose/travel; block side effects, fluid height and generic attribute system remain incomplete |
| play | serverbound | 0x22 | vehicle_move | — | unimplemented |  |
| play | serverbound | 0x23 | steer_boat | — | unimplemented |  |
| play | serverbound | 0x24 | pick_item_from_block | PickBlock | partial | Native static clone result for every 26.1 block state, with creative include-data support for block-state properties. Shared hotbar search and selection; Saved block entities, banner patterns, stored container contents and operator-only block-entity data are outside this policy |
| play | serverbound | 0x25 | pick_item_from_entity | PickEntity | partial | ACK-visible living targets within eye-to-box reach. Select or swap matching inventory stacks, or create a single native pick result in creative; Spawn eggs and armor stand item for supported living entities. No vehicle, item-frame or privileged avatar profile behavior |
| play | serverbound | 0x26 | ping_request | — | unimplemented |  |
| play | serverbound | 0x27 | craft_recipe_request | CraftRecipeRequest | partial | Optional 1030 crafting + 107 cooking recipe autofill; own screen/category guards, canonical inputs and ghost; Plain componentless material only; cooking overflow return rejected; no advancement discovery |
| play | serverbound | 0x28 | abilities | ClientAbilities | module | Creative/visibility flight toggle and allowed abilities; No survival movement simulation |
| play | serverbound | 0x29 | block_dig | PlayerDigging | partial | Creative immediate and survival timed start/abort/finish mining; shared paired/support plans, finite tool damage, canonical unenchanted block loot and reserved container content drops; sequence ACK; No changing-condition progress retention, enchantments, dynamic loot adapter, XP or full support/physics simulation |
| play | serverbound | 0x2a | entity_action | PlayerAction | partial | PlayerVisibilityModule sprint flags and optional bed exit with owner validation; Mounted and Elytra actions are open |
| play | serverbound | 0x2b | player_input | PlayerInput | module | Visibility/creative crouch selection and combat eye/body height; Input is not a physics engine |
| play | serverbound | 0x2c | player_loaded | PlayerLoaded | ignored | Decoded; no game simulation / reconfiguration behavior |
| play | serverbound | 0x2d | pong | — | unimplemented |  |
| play | serverbound | 0x2e | recipe_book | RecipeBookState | partial | Optional four-book open/filter preferences with target enum order; No player recipe discovery/advancement persistence |
| play | serverbound | 0x2f | displayed_recipe | RecipeSeen | ignored | Optional seen acknowledgement consumed without extra per-player history; Module sends no highlight flags; no advancement discovery |
| play | serverbound | 0x30 | name_item | — | unimplemented |  |
| play | serverbound | 0x31 | resource_pack_receive | — | unimplemented |  |
| play | serverbound | 0x32 | advancement_tab | SeenAdvancements | implemented | Native opened-tab and closed-screen actions. Optional module selects known displayed roots. |
| play | serverbound | 0x33 | select_trade | — | unimplemented |  |
| play | serverbound | 0x34 | set_beacon_effect | — | unimplemented |  |
| play | serverbound | 0x35 | held_item_slot | SelectHotbar | partial | Creative canonical inventory, common slot operations and optional creative outside-slot drop; No custom components, survival consumption or crafting; external generic containers use their optional module |
| play | serverbound | 0x36 | update_command_block | — | unimplemented |  |
| play | serverbound | 0x37 | update_command_block_minecart | — | unimplemented |  |
| play | serverbound | 0x38 | set_creative_slot | SetCreativeSlot | partial | Mode-gated canonical creative slots, validated damage, enchantments, block state, food and potion contents component subset, and optional outside drops; Bounded native enchantment map preserved; only optional Protection/Feather Falling server effects, not full components or enchantments |
| play | serverbound | 0x39 | set_game_rule | — | unimplemented |  |
| play | serverbound | 0x3a | update_jigsaw_block | — | unimplemented |  |
| play | serverbound | 0x3b | update_structure_block | — | unimplemented |  |
| play | serverbound | 0x3c | set_test_block | — | unimplemented |  |
| play | serverbound | 0x3d | update_sign | — | unimplemented |  |
| play | serverbound | 0x3e | spectate_entity | — | unimplemented |  |
| play | serverbound | 0x3f | arm_animation | SwingArm | module | Visible arm swing / cosmetic crouch metadata; Input is not a physics engine |
| play | serverbound | 0x40 | spectate | — | unimplemented |  |
| play | serverbound | 0x41 | test_instance_block_action | — | unimplemented |  |
| play | serverbound | 0x42 | block_place | UseItemOn | partial | Common placement and toggles, shared containers, beds, cauldron exchanges and optional main/offhand spawn eggs. Finite survival consumption, creative preservation and sequence ACK; No complete specialized placement/outline/support/redstone; adventure block edits denied by default |
| play | serverbound | 0x43 | use_item | UseItem | partial | Optional buckets, timed food/drink including two base Water Breathing potions, shields, ordinary bows, fishing and spawn eggs on source fluids. Sequence ACK and active-hand metadata; Bows use ordinary ammunition. Flame requires the fire policy. Special arrows and crossbows remain open |
| play | serverbound | 0x44 | custom_click_action | — | unimplemented |  |
| play | clientbound | 0x00 | bundle_delimiter | — | unimplemented |  |
| play | clientbound | 0x01 | spawn_entity | SpawnEntity | partial | Optional players, living entities, items, XP, arrows and fishing bobbers. Arrow and bobber spawns carry velocity and owner ID; Natural spawning and AI are limited to supported policies such as zombies |
| play | clientbound | 0x02 | animation | EntityAnimation | partial | Hand swing, optional bed wake animation and spawned-viewer relay; Player entity subset; no generic mob simulation, online skins or every metadata type |
| play | clientbound | 0x03 | statistics | Statistics | implemented | Optional request-driven absolute totals for dirty counters and empty replies. All nine Java 26.1 category and value ID spaces. |
| play | clientbound | 0x04 | acknowledge_player_digging | BlockAck | partial | CreativeModule authoritative edit/inventory responses; Other inventory/block interaction modules absent |
| play | clientbound | 0x05 | block_break_animation | BlockBreakAnimation | partial | Bounded active survival miner progress/clear to same-instance ACKed viewers; No global mining tick; progress resets on ground/submersion condition changes |
| play | clientbound | 0x06 | tile_entity_data | — | unimplemented |  |
| play | clientbound | 0x07 | block_action | — | unimplemented |  |
| play | clientbound | 0x08 | block_change | BlockUpdate | partial | Authoritative live block update for player interactions and optional bounded water simulation; Only ACK-visible chunks; synchronous Instance edits require explicit publication; no complete fluid/lava behavior |
| play | clientbound | 0x09 | boss_bar | — | unimplemented |  |
| play | clientbound | 0x0a | difficulty | ServerDifficulty | partial | Optional vitality difficulty and current application spawn GlobalPos/yaw/pitch; Display/state transport; difficulty does not enable automatic survival simulation |
| play | clientbound | 0x0b | chunk_batch_finished | ChunkBatchFinished | transport | Play session, chunk and message transport; No automatic vanilla simulation or physical light calculation |
| play | clientbound | 0x0c | chunk_batch_start | ChunkBatchStart | transport | Play session, chunk and message transport; No automatic vanilla simulation or physical light calculation |
| play | clientbound | 0x0d | chunk_biomes | ChunkBiomes | transport | Explicit biome palette publication for edited chunks in the acknowledged player view. Edits to a batch in flight are coalesced and published after its acknowledgment.; At most 64 chunk coordinates per API call. Publication sends palettes from the modified store and skips unedited chunks. |
| play | clientbound | 0x0e | clear_titles | — | unimplemented |  |
| play | clientbound | 0x0f | tab_complete | — | unimplemented |  |
| play | clientbound | 0x10 | declare_commands | — | unimplemented |  |
| play | clientbound | 0x11 | close_window | CloseScreen | partial | Scoped generic/crafting screen close and canonical inventory restoration; No persistence or all specialized menu semantics |
| play | clientbound | 0x12 | window_items | ContainerContent | partial | Canonical inventory/container contents with validated damage, enchantments, block state, food and potion contents component subset; Not all components, enchantment effects or specialized screens |
| play | clientbound | 0x13 | craft_progress_bar | WindowProperty | partial | Optional furnace property 0..3: remaining/total fuel and current/total cooking ticks; Selected furnace policies only; viewer progress sampled at configured interval |
| play | clientbound | 0x14 | set_slot | ContainerSlot | partial | Canonical inventory/container contents with validated damage/enchantment/block-state/food component subset; Not all components, enchantment effects or specialized screens |
| play | clientbound | 0x15 | cookie_request | — | unimplemented |  |
| play | clientbound | 0x16 | set_cooldown | SetCooldown | partial | Optional item-group cooldown for native chorus fruit with reset on scoped teardown; Not every use-cooldown group/item behavior |
| play | clientbound | 0x17 | chat_suggestions | — | unimplemented |  |
| play | clientbound | 0x18 | custom_payload | — | unimplemented |  |
| play | clientbound | 0x19 | damage_event | DamageEvent | partial | Optional player/application living-entity damage source routed to spawned same-instance viewers; Source IDs come from the sent damage registry; not all entity statuses/damage tags/armor/effects |
| play | clientbound | 0x1a | debug_block_value | — | unimplemented |  |
| play | clientbound | 0x1b | debug_chunk_value | — | unimplemented |  |
| play | clientbound | 0x1c | debug_entity_value | — | unimplemented |  |
| play | clientbound | 0x1d | debug_event | — | unimplemented |  |
| play | clientbound | 0x1e | debug_sample | — | unimplemented |  |
| play | clientbound | 0x1f | hide_message | — | unimplemented |  |
| play | clientbound | 0x20 | kick_disconnect | PlayDisconnect | transport | Play session, chunk and message transport; No automatic vanilla simulation or physical light calculation |
| play | clientbound | 0x21 | profileless_chat | — | unimplemented |  |
| play | clientbound | 0x22 | entity_status | EntityStatus | partial | Death status 3, death particles 60, drowning particles 67, tool/weapon/shield break 47/48, armor break 49/50/51/52, use finished 9, chorus teleport 46, sheep eating 10 and fishing pull 31; Coverage is limited to the listed statuses and installed policies |
| play | clientbound | 0x23 | sync_entity_position | EntityPositionSync | partial | Optional player/item absolute motion and application-owned living-entity move API; No generic mob behavior, online skins or every metadata type; item physics is bounded and approximate |
| play | clientbound | 0x24 | explosion | — | unimplemented |  |
| play | clientbound | 0x25 | unload_chunk | UnloadChunk | transport | Play session, chunk and message transport; No automatic vanilla simulation or physical light calculation |
| play | clientbound | 0x26 | game_state_change | GameEvent | partial | Play and chunk bootstrap plus the optional missing respawn bed notification; Other game event policies remain open |
| play | clientbound | 0x27 | game_rule_values | — | unimplemented |  |
| play | clientbound | 0x28 | game_test_highlight_pos | — | unimplemented |  |
| play | clientbound | 0x29 | open_horse_window | — | unimplemented |  |
| play | clientbound | 0x2a | hurt_animation | HurtAnimation | partial | Optional player/application living-entity hurt animation to spawned same-instance viewers; Player hit direction; living-entity direction is currently zero; no complete damage/effect behavior |
| play | clientbound | 0x2b | initialize_world_border | — | unimplemented |  |
| play | clientbound | 0x2c | keep_alive | KeepAlive | transport | Play session, chunk and message transport; No automatic vanilla simulation or physical light calculation |
| play | clientbound | 0x2d | map_chunk | ChunkDataAndLight | transport | Paletted blocks/quart biomes, bounded ACK transport and deferred block repair; optional physical light and native heightmaps; LightingModule is opt-in; no implicit vanilla simulation or native ticketed chunk scheduling; new GUI validation pending |
| play | clientbound | 0x2e | world_event | LevelEvent | partial | Local block destruction and sheep grazing use event 2001 with the original state ID. Optional lava reactions use the native fizz event 1501 for nearby players with the chunk acknowledged; Application code can send other event types. General world event simulation remains open |
| play | clientbound | 0x2f | world_particles | SimpleParticle | partial | Payload-free particles for supported optional policies, including fishing wake, bubbles and splash; Particles with type-specific payloads are open |
| play | clientbound | 0x30 | update_light | LightUpdate | partial | LightingModule: state dampening/emission, native face occlusion, coalesced updates to ACK-visible chunks; Bounded finite-halo recomputation; no native incremental light/ticket scheduler; new GUI validation pending |
| play | clientbound | 0x31 | login | JoinGame | transport | Play session, chunk and message transport; No automatic vanilla simulation or physical light calculation |
| play | clientbound | 0x32 | low_disk_space_warning | — | unimplemented |  |
| play | clientbound | 0x33 | map | — | unimplemented |  |
| play | clientbound | 0x34 | trade_list | — | unimplemented |  |
| play | clientbound | 0x35 | rel_entity_move | EntityMove | partial | Optional ACK-view/instance player replication and bounded item entities; item stack/no-gravity metadata, relative/absolute motion and cleanup; No generic mob behavior, online skins or every metadata type; item physics is bounded and approximate |
| play | clientbound | 0x36 | entity_move_look | EntityMoveLook | partial | PlayerVisibilityModule replication, Tab, pose/equipment/animation; Player entity subset; no generic mob simulation, online skins or every metadata type |
| play | clientbound | 0x37 | move_minecart | — | unimplemented |  |
| play | clientbound | 0x38 | entity_look | EntityLook | partial | PlayerVisibilityModule replication, Tab, pose/equipment/animation; Player entity subset; no generic mob simulation, online skins or every metadata type |
| play | clientbound | 0x39 | vehicle_move | — | unimplemented |  |
| play | clientbound | 0x3a | open_book | — | unimplemented |  |
| play | clientbound | 0x3b | open_window | OpenScreen | partial | Shared screen IDs for containers, workbench, furnace, blast furnace and smoker; No trade/stonecutter/smithing screens |
| play | clientbound | 0x3c | open_sign_entity | — | unimplemented |  |
| play | clientbound | 0x3d | ping | — | unimplemented |  |
| play | clientbound | 0x3e | ping_response | — | unimplemented |  |
| play | clientbound | 0x3f | craft_recipe_response | CraftRecipeGhost | partial | Optional normal recipe ghost display for missing materials; No special recipe display behavior |
| play | clientbound | 0x40 | abilities | PlayerAbilities | transport | Play session, chunk and message transport; No automatic vanilla simulation or physical light calculation |
| play | clientbound | 0x41 | player_chat | — | unimplemented |  |
| play | clientbound | 0x42 | end_combat_event | — | unimplemented |  |
| play | clientbound | 0x43 | enter_combat_event | — | unimplemented |  |
| play | clientbound | 0x44 | death_combat_event | DeathCombatEvent | partial | Vitals sends the player's entity ID and death message to the victim after fatal damage, and can resend the screen during state repair; Message selection is application policy |
| play | clientbound | 0x45 | player_remove | PlayerInfoRemove | partial | PlayerVisibilityModule replication, Tab, pose/equipment/animation; Player entity subset; no generic mob simulation, online skins or every metadata type |
| play | clientbound | 0x46 | player_info | PlayerInfoUpdate | partial | PlayerVisibilityModule replication, Tab, pose/equipment/animation; Player entity subset; no generic mob simulation, online skins or every metadata type |
| play | clientbound | 0x47 | face_player | — | unimplemented |  |
| play | clientbound | 0x48 | position | SynchronizePlayerPosition | transport | Play session, chunk and message transport; No automatic vanilla simulation or physical light calculation |
| play | clientbound | 0x49 | player_rotation | — | unimplemented |  |
| play | clientbound | 0x4a | recipe_book_add | RecipeBookAdd | partial | Ordered selected crafting/cooking displays; one initial reset, bounded 64-entry batches, rebuild on removal; All selected recipes unlocked; special crafting serializers absent |
| play | clientbound | 0x4b | recipe_book_remove | — | unimplemented |  |
| play | clientbound | 0x4c | recipe_book_settings | RecipeBookSettings | partial | Optional crafting/furnace/blast/smoker preferences; Preferences do not implement processing screens |
| play | clientbound | 0x4d | entity_destroy | RemoveEntities | partial | Optional ACK-view/instance player, item and application living-entity cleanup; No generic mob behavior, online skins or every metadata type; item physics is bounded and approximate |
| play | clientbound | 0x4e | remove_entity_effect | RemoveEntityEffect | partial | Optional expiry, hidden-layer restoration, milk/honey, death and scoped effect cleanup with current-state repair; Only the explicitly supported optional status policy |
| play | clientbound | 0x4f | reset_score | — | unimplemented |  |
| play | clientbound | 0x50 | remove_resource_pack | — | unimplemented |  |
| play | clientbound | 0x51 | add_resource_pack | — | unimplemented |  |
| play | clientbound | 0x52 | respawn | Respawn | partial | Same-instance respawn, optional bed selection, post-ACK safe fallback and resynchronization of player and world state; Cross-world transfer and respawn anchors remain open |
| play | clientbound | 0x53 | entity_head_rotation | EntityHeadLook | partial | PlayerVisibilityModule replication, Tab, pose/equipment/animation; Player entity subset; no generic mob simulation, online skins or every metadata type |
| play | clientbound | 0x54 | multi_block_change | SectionBlocksUpdate | partial | Section-grouped player interaction and optional water changes after atomic block commit; Only ACK-visible chunks; bounded water subset, not all vanilla fluid/block behavior |
| play | clientbound | 0x55 | select_advancement_tab | SelectAdvancementTab | implemented | Nullable root identifier, sent when the selection changes. |
| play | clientbound | 0x56 | server_data | — | unimplemented |  |
| play | clientbound | 0x57 | action_bar | ActionBarText | partial | Localized optional bed availability, safety and obstruction notices; Only policies that explicitly send action-bar components |
| play | clientbound | 0x58 | world_border_center | — | unimplemented |  |
| play | clientbound | 0x59 | world_border_lerp_size | — | unimplemented |  |
| play | clientbound | 0x5a | world_border_size | — | unimplemented |  |
| play | clientbound | 0x5b | world_border_warning_delay | — | unimplemented |  |
| play | clientbound | 0x5c | world_border_warning_reach | — | unimplemented |  |
| play | clientbound | 0x5d | camera | — | unimplemented |  |
| play | clientbound | 0x5e | update_view_position | SetCenterChunk | transport | Play session, chunk and message transport; No automatic vanilla simulation or physical light calculation |
| play | clientbound | 0x5f | update_view_distance | — | unimplemented |  |
| play | clientbound | 0x60 | set_cursor_item | — | unimplemented |  |
| play | clientbound | 0x61 | spawn_position | SetSpawnPosition | partial | Optional vitality difficulty and current application spawn GlobalPos/yaw/pitch; Display/state transport; difficulty does not enable automatic survival simulation |
| play | clientbound | 0x62 | scoreboard_display_objective | — | unimplemented |  |
| play | clientbound | 0x63 | entity_metadata | EntityMetadata | partial | Selected player, living, item, XP and effect states. Player air, sleeping pose and optional bed coordinate. Arrow flags, bobber state, sheep wool and farm variants; Other animal variants and farm sound variants remain open |
| play | clientbound | 0x64 | attach_entity | — | unimplemented |  |
| play | clientbound | 0x65 | entity_velocity | EntityVelocity | partial | Optional item/living physics and player impulse vectors with native gear resistance, shield collision/immunity ordering, PvP owner-only velocity and guarded tracker publication; Bounded basic item physics and client-controlled player motion; no complete vanilla velocity/movement solver |
| play | clientbound | 0x66 | entity_equipment | EntityEquipment | partial | PlayerVisibilityModule replication, Tab, pose/equipment/animation; Player entity subset; no generic mob simulation, online skins or every metadata type |
| play | clientbound | 0x67 | experience | SetExperience | partial | Manual state, native float32 point gain, orb collection and optional player death XP loss or retention; serialized HUD repair; Optional ore, unequipped adult/baby zombie, default adult farm-animal and breeding policies award XP; Mending and other mob rewards remain open |
| play | clientbound | 0x68 | update_health | UpdateHealth | partial | Vitals synchronizes health, food and saturation on damage, death and respawn; optional food and metabolism policies update the same state; Only the installed gameplay policies produce changes |
| play | clientbound | 0x69 | held_item_slot | SetHotbar | partial | CreativeModule authoritative edit/inventory responses; Other inventory/block interaction modules absent |
| play | clientbound | 0x6a | scoreboard_objective | — | unimplemented |  |
| play | clientbound | 0x6b | set_passengers | — | unimplemented |  |
| play | clientbound | 0x6c | set_player_inventory | SetPlayerInventorySlot | partial | Canonical native inventory correction independent of open menu; hotbar, armor and hidden offhand mapping; Supported item component subset; not crafting/output window coordinates |
| play | clientbound | 0x6d | teams | — | unimplemented |  |
| play | clientbound | 0x6e | scoreboard_score | — | unimplemented |  |
| play | clientbound | 0x6f | simulation_distance | — | unimplemented |  |
| play | clientbound | 0x70 | set_title_subtitle | — | unimplemented |  |
| play | clientbound | 0x71 | update_time | UpdateTime | transport | Play session, chunk and message transport; No automatic vanilla simulation or physical light calculation |
| play | clientbound | 0x72 | set_title_text | — | unimplemented |  |
| play | clientbound | 0x73 | set_title_time | — | unimplemented |  |
| play | clientbound | 0x74 | entity_sound_effect | — | unimplemented |  |
| play | clientbound | 0x75 | sound_effect | NamedSound | partial | Inline named sound holder for optional consumables, projectiles, fishing, farm feeding, animal products, cauldrons and buckets; Optional player/spawned-viewer relay; not full sound registry/audibility/ambient simulation |
| play | clientbound | 0x76 | start_configuration | — | unimplemented |  |
| play | clientbound | 0x77 | stop_sound | — | unimplemented |  |
| play | clientbound | 0x78 | store_cookie | — | unimplemented |  |
| play | clientbound | 0x79 | system_chat | SystemChat | transport | Play session, chunk and message transport; No automatic vanilla simulation or physical light calculation |
| play | clientbound | 0x7a | playerlist_header | — | unimplemented |  |
| play | clientbound | 0x7b | nbt_query_response | — | unimplemented |  |
| play | clientbound | 0x7c | collect | CollectItem | partial | Canonical item pickup or one XP share animation before removal; bounded source validation; XP Mending and all item/environment rules absent |
| play | clientbound | 0x7d | entity_teleport | — | unimplemented |  |
| play | clientbound | 0x7e | test_instance_block_status | — | unimplemented |  |
| play | clientbound | 0x7f | set_ticking_state | — | unimplemented |  |
| play | clientbound | 0x80 | step_tick | — | unimplemented |  |
| play | clientbound | 0x81 | transfer | — | unimplemented |  |
| play | clientbound | 0x82 | advancements | UpdateAdvancements | implemented | Native reset, additions, removal IDs, display data, criteria timestamps and toast flag. Optional developer-defined tree and bounded in-memory progress. |
| play | clientbound | 0x83 | entity_update_attributes | EntityAttributes | partial | Optional player/living-entity max-health and generic bounded attribute codec; Most attributes and general modifier replication remain open |
| play | clientbound | 0x84 | entity_effect | EntityEffect | partial | Optional 18 player status effects with pulse, damage, absorption, hunger and breathing policies and late-viewer snapshot; No full 40-effect/attribute/potion system or raid/trial simulation; zero-based target effect registry IDs |
| play | clientbound | 0x85 | declare_recipes | RecipeProperties | partial | Selected processing provider sends native furnace/blast/smoker input sets; shared crafting initialization; Stonecutter display list empty; no full processing family |
| play | clientbound | 0x86 | tags | — | unimplemented |  |
| play | clientbound | 0x87 | set_projectile_power | — | unimplemented |  |
| play | clientbound | 0x88 | custom_report_details | — | unimplemented |  |
| play | clientbound | 0x89 | server_links | — | unimplemented |  |
| play | clientbound | 0x8a | tracked_waypoint | — | unimplemented |  |
| play | clientbound | 0x8b | clear_dialog | — | unimplemented |  |
| play | clientbound | 0x8c | show_dialog | — | unimplemented |  |
