-include Makefile.options
version?=dev
image?=airenas/ts-worker:$(version)
############################################
docker/build: 
	cd ./../../../ && docker build -t $(image) \
		--secret id=gh_token,env=GH_TOKEN \
		--build-arg BUILD_VERSION=$(version) -f build/transcriber_simple/worker/Dockerfile .
.PHONY: docker/build
docker/push: docker/build
	docker push $(image)
.PHONY: docker/push
############################################
.EXPORT_ALL_VARIABLES:

