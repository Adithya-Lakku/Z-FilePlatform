from arq.connections import RedisSettings

REDISSETTINGS = RedisSettings(
    host='redis',
    port=6379,
    database=0
)