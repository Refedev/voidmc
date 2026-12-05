"""Resource limits for the protocol core. Game settings belong to Instance/Player."""
from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class ServerConfig:
    host: str = "0.0.0.0"
    port: int = 25565
    motd: str = "Python Minecraft Framework"
    brand: str = "pyframework"
    max_players: int = 20
    view_distance: int = 8
    simulation_distance: int = 6
    compression_threshold: int = 256
    compression_level: int = 1
    chunk_batch_size: int = 16
    chunk_prefetch_batches: int = 2
    pending_block_updates: int = 512
    block_store_chunks: int = 1024
    chunk_cache_bytes: int = 16 * 1024 * 1024
    chunk_cache_entries: int = 1024
    frame_cache_bytes: int = 16 * 1024 * 1024
    frame_cache_entries: int = 1024
    lighting_cache_bytes: int = 32 * 1024 * 1024
    lighting_cache_entries: int = 2048
    lighting_prepared_bytes: int = 32 * 1024 * 1024
    lighting_prepared_entries: int = 2048
    worker_cores: int = 0
    chunk_workers: int = 0
    network_workers: int = 0
    physics_workers: int = 0
    keepalive_interval: float = 10.0
    keepalive_timeout: float = 30.0
    read_timeout: float = 30.0
    write_timeout: float = 10.0
    log_level: str = "INFO"
    log_dir: str | None = None
    file_log_level: str = "INFO"
    data_dir: Path = Path(__file__).parent / "data"
    proxy_mode: str = "none"
    velocity_secret: str | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.port <= 65535:
            raise ValueError("port must be between 0 and 65535")
        if not 2 <= self.view_distance <= 32:
            raise ValueError("view_distance must be between 2 and 32")
        if not 1 <= self.simulation_distance <= 32:
            raise ValueError("simulation_distance must be between 1 and 32")
        if self.max_players < 1 or not 1 <= self.chunk_batch_size <= 64:
            raise ValueError("max_players must be >= 1 and chunk_batch_size must be 1..64")
        if type(self.chunk_prefetch_batches) is not int or not 0 <= self.chunk_prefetch_batches <= 8:
            raise ValueError("chunk_prefetch_batches must be 0..8")
        if type(self.worker_cores) is not int or not 0 <= self.worker_cores <= 128:
            raise ValueError("worker_cores must be 0..128 (0 = auto)")
        if type(self.chunk_workers) is not int or not 0 <= self.chunk_workers <= 64:
            raise ValueError("chunk_workers must be 0..64 (0 = auto)")
        if type(self.network_workers) is not int or not 0 <= self.network_workers <= 32:
            raise ValueError("network_workers must be 0..32 (0 = auto)")
        if type(self.physics_workers) is not int or not 0 <= self.physics_workers <= 32:
            raise ValueError("physics_workers must be 0..32 (0 = auto)")
        if type(self.pending_block_updates) is not int or not 1 <= self.pending_block_updates <= 65536:
            raise ValueError('pending_block_updates must be1..65536')
        if not -1 <= self.compression_level <= 9:
            raise ValueError("compression_level must be between -1 and 9")
        for field in (
            "block_store_chunks", "chunk_cache_bytes", "chunk_cache_entries",
            "frame_cache_bytes", "frame_cache_entries",
            "lighting_cache_bytes", "lighting_cache_entries",
            "lighting_prepared_bytes", "lighting_prepared_entries",
        ):
            if getattr(self, field) < 0:
                raise ValueError(f"{field} cannot be negative")
        for field in ("keepalive_interval", "keepalive_timeout", "read_timeout", "write_timeout"):
            if getattr(self, field) <= 0:
                raise ValueError(f"{field} must be positive")
        if self.proxy_mode not in ("none", "velocity"):
            raise ValueError("proxy_mode must be 'none' or 'velocity'")
        if self.proxy_mode == "velocity" and (not isinstance(self.velocity_secret, str) or not self.velocity_secret):
            raise ValueError("velocity_secret must be a non-empty string when proxy_mode='velocity'")
