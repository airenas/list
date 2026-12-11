version?=dev
image?=airenas/ts-gateway:$(version)
############################################
docker/build: 
	cd ./../../../ && docker build -t $(image) --build-arg BUILD_VERSION=$(version) -f build/transcriber_simple/gateway/Dockerfile .
.PHONY: docker/build
docker/push: docker/build
	docker push $(image)
.PHONY: docker/push
############################################
.EXPORT_ALL_VARIABLES:

