from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    pipe = None

    def beginGlobal(self):
        # Load the model here, once. In IGlobal the configuration is self.config.
        from ai.common.models.transformers import pipeline

        self.pipe = pipeline(self.config.task, model=self.config.model)

    def endGlobal(self):
        client = getattr(self.pipe, '_client', None)
        if client:
            client.disconnect()
        self.pipe = None
