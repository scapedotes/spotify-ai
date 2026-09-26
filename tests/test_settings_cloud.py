"""Tests for cloud-provider settings integration."""

from spotify_ai.config.settings import Settings


class TestCloudProviderSettings:
    """Verify cloud provider settings and config methods."""

    def test_default_provider_is_aws(self, monkeypatch):
        # Assert the in-code default, not the working tree's .env: a developer
        # configured for another provider would otherwise fail a test about the
        # shipped default.
        monkeypatch.delenv("CLOUD_PROVIDER", raising=False)
        s = Settings(_env_file=None)  # type: ignore[call-arg]
        assert s.cloud_provider == "aws"

    def test_get_db_config_aws(self):
        s = Settings(
            cloud_provider="aws",
            rds_host="myhost.cluster.us-east-1.rds.amazonaws.com",
            rds_port=5432,
            rds_db="spotify",
            rds_user="admin",
            rds_password="secret",
        )
        cfg = s.get_db_config()
        assert cfg["host"] == "myhost.cluster.us-east-1.rds.amazonaws.com"
        assert cfg["port"] == 5432
        assert cfg["database"] == "spotify"
        assert cfg["username"] == "admin"
        assert cfg["password"] == "secret"

    def test_get_db_config_oracle(self):
        s = Settings(
            cloud_provider="oracle",
            oracle_host="myhost.oracle.com",
            oracle_port=1521,
            oracle_db="spotify",
            oracle_user="admin",
            oracle_password="secret",
            oracle_service_name="spotify_svc",
            oracle_region="us-ashburn-1",
        )
        cfg = s.get_db_config()
        assert cfg["host"] == "myhost.oracle.com"
        assert cfg["port"] == 1521
        assert cfg["database"] == "spotify"
        assert cfg["service_name"] == "spotify_svc"
        assert cfg["region"] == "us-ashburn-1"

    def test_get_db_config_alibaba(self):
        s = Settings(
            cloud_provider="alibaba",
            alibaba_host="pgm-bp1xxxxx.pg.rds.aliyuncs.com",
            alibaba_port=5432,
            alibaba_db="spotify",
            alibaba_user="admin",
            alibaba_password="secret",
            alibaba_region="cn-hangzhou",
        )
        cfg = s.get_db_config()
        assert cfg["host"] == "pgm-bp1xxxxx.pg.rds.aliyuncs.com"
        assert cfg["port"] == 5432
        assert cfg["region"] == "cn-hangzhou"

    def test_get_db_config_azure(self):
        s = Settings(
            cloud_provider="azure",
            azure_host="myserver.postgres.database.azure.com",
            azure_port=5432,
            azure_db="spotify",
            azure_user="admin",
            azure_password="secret",
            azure_region="eastus",
        )
        cfg = s.get_db_config()
        assert cfg["host"] == "myserver.postgres.database.azure.com"
        assert cfg["region"] == "eastus"

    def test_get_db_config_google(self):
        s = Settings(
            cloud_provider="google",
            gcp_host="10.0.0.1",
            gcp_port=5432,
            gcp_db="spotify",
            gcp_user="admin",
            gcp_password="secret",
            gcp_project_id="my-project",
            gcp_region="us-central1",
        )
        cfg = s.get_db_config()
        assert cfg["host"] == "10.0.0.1"
        assert cfg["project_id"] == "my-project"
        assert cfg["region"] == "us-central1"

    def test_get_db_config_unknown_raises(self):
        s = Settings(cloud_provider="nonexistent")
        try:
            s.get_db_config()
            assert False, "Expected ValueError"
        except ValueError:
            pass

    def test_rds_dsn_default(self):
        s = Settings(
            rds_host="localhost",
            rds_port=5432,
            rds_db="spotify",
            rds_user="u",
            rds_password="p",
        )
        assert "postgresql://u:p@localhost:5432/spotify" in s.rds_dsn
        assert "postgresql+asyncpg://" in s.rds_async_dsn

    def test_resolved_storage_provider_falls_back_to_cloud_provider(self):
        s = Settings(cloud_provider="oracle", cloud_storage_provider="")
        assert s.resolved_storage_provider == "oracle"

    def test_resolved_storage_provider_overrides(self):
        s = Settings(cloud_provider="aws", cloud_storage_provider="google")
        assert s.resolved_storage_provider == "google"

    def test_get_storage_config_aws(self):
        s = Settings(
            cloud_provider="aws",
            cloud_storage_provider="aws",
            s3_bucket="my-bucket",
            s3_region="us-east-1",
            s3_prefix="spotify-ai/",
        )
        cfg = s.get_storage_config()
        assert cfg["bucket_name"] == "my-bucket"
        assert cfg["region"] == "us-east-1"
        assert cfg["prefix"] == "spotify-ai/"

    def test_get_storage_config_oracle(self):
        s = Settings(
            cloud_provider="oracle",
            oracle_namespace="mynamespace",
            oracle_bucket="mybucket",
            oracle_storage_region="us-ashburn-1",
        )
        cfg = s.get_storage_config()
        assert cfg["namespace"] == "mynamespace"
        assert cfg["bucket_name"] == "mybucket"
        assert cfg["region"] == "us-ashburn-1"

    def test_get_llm_config_proxy(self):
        s = Settings(
            llm_provider="proxy",
            proxy_endpoint="http://localhost:4000",
            proxy_token="tk123",
            proxy_model="gemini-2.5-flash",
        )
        cfg = s.get_llm_config()
        assert cfg["endpoint"] == "http://localhost:4000"
        assert cfg["token"] == "tk123"
        assert cfg["model"] == "gemini-2.5-flash"

    def test_get_llm_config_oracle_genai(self):
        s = Settings(
            llm_provider="oracle_genai",
            oci_genai_endpoint="https://inference.generativeai.us-chicago-1.oci.oraclecloud.com",
            oci_genai_compartment_id="ocid1.compartment.oc1..xxxx",
            oci_genai_model_id="cohere.command-r-plus",
        )
        cfg = s.get_llm_config()
        assert "oraclecloud.com" in cfg["endpoint"]
        assert cfg["model_id"] == "cohere.command-r-plus"

    def test_get_llm_config_azure_openai(self):
        s = Settings(
            llm_provider="azure_openai",
            azure_openai_endpoint="https://my-resource.openai.azure.com",
            azure_openai_api_key="key123",
            azure_openai_deployment_name="gpt-4",
        )
        cfg = s.get_llm_config()
        assert cfg["deployment_name"] == "gpt-4"
        assert cfg["api_key"] == "key123"

    def test_get_llm_config_google_vertexai(self):
        s = Settings(
            llm_provider="google_vertexai",
            gcp_vertexai_project_id="my-project",
            gcp_vertexai_location="us-central1",
            gcp_vertexai_model_id="gemini-1.5-pro",
        )
        cfg = s.get_llm_config()
        assert cfg["project_id"] == "my-project"
        assert cfg["location"] == "us-central1"

    def test_get_llm_config_alibaba_tongyi(self):
        s = Settings(
            llm_provider="alibaba_tongyi",
            alibaba_genai_api_key="sk-xxx",
            alibaba_genai_endpoint="https://dashscope.aliyuncs.com",
            alibaba_genai_model_id="qwen-plus",
        )
        cfg = s.get_llm_config()
        assert cfg["api_key"] == "sk-xxx"
        assert cfg["model_id"] == "qwen-plus"

    def test_get_llm_config_unknown_raises(self):
        s = Settings(llm_provider="bogus")
        try:
            s.get_llm_config()
            assert False, "Expected ValueError"
        except ValueError:
            pass
