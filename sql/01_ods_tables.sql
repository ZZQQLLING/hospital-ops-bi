CREATE TABLE IF NOT EXISTS public.ods_mz_jsmxb (
    jzlsh      VARCHAR(24) PRIMARY KEY,
    jsrq       DATE NOT NULL,
    ksdm       VARCHAR(10) NOT NULL,
    ksmc       VARCHAR(50) NOT NULL,
    hzbh       VARCHAR(20) NOT NULL,
    zfy        NUMERIC(10,2) NOT NULL,
    ybje       NUMERIC(10,2) NOT NULL,
    zfje       NUMERIC(10,2) NOT NULL
);

CREATE TABLE IF NOT EXISTS public.ods_mz_jcmxb (
    jcid       VARCHAR(24) PRIMARY KEY,
    jzlsh      VARCHAR(24) NOT NULL,
    jcrq       DATE NOT NULL,
    jcxm       VARCHAR(60) NOT NULL,
    jcfy       NUMERIC(10,2) NOT NULL,
    zxksdm     VARCHAR(10) NOT NULL,
    zxksmc     VARCHAR(50) NOT NULL
);

CREATE TABLE IF NOT EXISTS public.ods_zy_jsmxb (
    zylsh      VARCHAR(24) PRIMARY KEY,
    cyrq       DATE NOT NULL,
    ksdm       VARCHAR(10) NOT NULL,
    ksmc       VARCHAR(50) NOT NULL,
    zyts       INT NOT NULL,
    zfy        NUMERIC(12,2) NOT NULL,
    ybje       NUMERIC(12,2) NOT NULL,
    zfje       NUMERIC(12,2) NOT NULL
);
